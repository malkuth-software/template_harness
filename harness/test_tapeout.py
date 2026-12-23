"""Unit tests for tapeout.py, tapeout_store.py and tapeout_app.py: local repositories stand in for the sources, a
function or a script for the build and a shell for ssh (no network). KeptTreeTests alone runs CMake, Ninja and cc on
a small project of its own."""
from __future__ import annotations
from dataclasses import replace
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Any
import unittest
from unittest import mock

import harness_testing
import tapeout
import macos_worker
import tapeout_app
from tapeout_store import (CONTENT_NAME, RECORD_NAME, Copies, Store, StoreError, held, problems_of, read_record,
                           remove_tree, split_location, write_record)

NAME: str = 'sdk-linux-x64-' + 'a' * 24
OTHER: str = 'sdk-linux-x64-' + 'b' * 24
TOOLS: str = 'tools-macos-arm64-' + 'c' * 24
QUICK: tapeout.Options = tapeout.Options(1)


def make_entry(folder: Path, name: str, apple_sdk: Any = False, text: str = 'archive') -> Path:
    """A finished entry directory with a program, a nested file and a link."""
    content: Path = folder / CONTENT_NAME
    (content / 'lib').mkdir(parents=True)
    (content / 'lib/libx.a').write_text(text, encoding='utf-8')
    (content / 'tool').write_text('#!/bin/sh\n', encoding='utf-8')
    (content / 'tool').chmod(0o755)
    (content / 'lib/liby.a').symlink_to('libx.a')
    (content / tapeout.GENERATED_NAME).write_text(json.dumps({'schema': 1, 'files': {'form.hpp': text}}),
                                                  encoding='utf-8')
    fields: dict[str, Any] = {'name': name, 'part': name.partition('-')[0], 'target': 'linux-x64', 'built_by': 'one',
                              'finished': 1.0, 'source': {'gui_forms': 'f' * 40}}
    if apple_sdk is not None:
        fields['apple_sdk'] = apple_sdk
    write_record(folder, fields)
    return folder


class Scratch(unittest.TestCase):
    def setUp(self) -> None:
        directory: tempfile.TemporaryDirectory[str] = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root: Path = Path(directory.name).resolve()
        # The store's directory, read as a host's copies are: the two have one layout.
        self.store: Copies = Copies(self.root / 'store')
        self.store.root.mkdir()


class EntryTests(Scratch):
    def place(self, name: str = NAME, **fields: Any) -> Path:
        made: Path = make_entry(self.root / ('made-' + name), name, **fields)
        return self.store.place(name, lambda destination: os.replace(made, destination))

    def test_what_is_placed_is_what_was_built(self) -> None:
        self.place()
        self.assertEqual(problems_of(self.store.entry(NAME), NAME), [])
        content: Path = self.store.entry(NAME) / CONTENT_NAME
        self.assertTrue((content / 'tool').stat().st_mode & 0o100)
        self.assertEqual(os.readlink(content / 'lib/liby.a'), 'libx.a')
        self.assertEqual(list((self.store.root / 'incoming').iterdir()), [])

    def test_a_transfer_that_breaks_off_leaves_no_entry(self) -> None:
        def broken(destination: Path) -> None:
            make_entry(destination, NAME)
            (destination / CONTENT_NAME / 'tool').unlink()
            raise StoreError('the transfer broke off')

        with self.assertRaisesRegex(StoreError, 'broke off'):
            self.store.place(NAME, broken)
        self.assertIsNone(self.store.record(NAME))
        self.assertEqual(list((self.store.root / 'incoming').iterdir()), [])

    def test_a_directory_without_its_whole_record_is_no_entry_and_is_never_replaced_unseen(self) -> None:
        self.place()
        record: Path = self.store.entry(NAME) / RECORD_NAME
        text: str = record.read_text(encoding='utf-8')
        damaged: str
        for damaged in ('', text[:100], text.replace('"built_by": "one"', '"built_by": "two"')):
            with self.subTest(length=len(damaged)):
                record.write_text(damaged, encoding='utf-8')
                self.assertIsNone(self.store.record(NAME))
                with self.assertRaisesRegex(StoreError, 'is in the way of .* and is no whole entry'):
                    self.place()
        # What removes a damaged copy (cached()) makes the way free.
        self.store.remove(NAME)
        self.place()
        self.assertEqual(problems_of(self.store.entry(NAME), NAME), [])

    def test_an_entry_placed_meanwhile_is_kept(self) -> None:
        self.place()
        later: Path = make_entry(self.root / 'later', NAME, text='later')
        self.store.place(NAME, lambda destination: os.replace(later, destination))
        self.assertEqual((self.store.entry(NAME) / CONTENT_NAME / 'lib/libx.a').read_text(encoding='utf-8'), 'archive')

    def test_of_two_placing_at_once_the_first_rename_wins(self) -> None:
        first: Path = make_entry(self.root / 'first', NAME)
        second: Path = make_entry(self.root / 'second', NAME, text='second')

        def fill(destination: Path) -> None:
            # Another process places its entry while this one is still filling.
            os.rename(first, self.store.entry(NAME))
            os.replace(second, destination)

        self.store.entry(NAME).parent.mkdir(parents=True)
        self.assertEqual(self.store.place(NAME, fill), self.store.entry(NAME))
        self.assertEqual((self.store.entry(NAME) / CONTENT_NAME / 'lib/libx.a').read_text(encoding='utf-8'), 'archive')
        self.assertEqual(list((self.store.root / 'incoming').iterdir()), [])
        self.store.remove(NAME)
        self.assertFalse(self.store.entry(NAME).exists())
        self.assertEqual(list((self.store.root / 'incoming').iterdir()), [])

    def test_every_kind_of_damage_is_named(self) -> None:
        def change(content: Path) -> None:
            (content / 'lib/libx.a').write_text('Archive', encoding='utf-8')

        def remove(content: Path) -> None:
            (content / 'tool').unlink()

        def add(content: Path) -> None:
            (content / 'extra').write_text('', encoding='utf-8')

        def redirect(content: Path) -> None:
            (content / 'lib/liby.a').unlink()
            (content / 'lib/liby.a').symlink_to('../tool')

        for damage, expected in ((change, 'lib/libx.a differs'), (remove, 'tool is missing'),
                                 (add, 'extra is not in the record'), (redirect, 'lib/liby.a differs')):
            with self.subTest(damage=damage.__name__):
                entry: Path = make_entry(self.root / damage.__name__, NAME)
                damage(entry / CONTENT_NAME)
                self.assertIn(expected, '; '.join(problems_of(entry, NAME)))
                with self.assertRaisesRegex(StoreError, 'arrived damaged'):
                    self.store.place(NAME, lambda destination: os.replace(entry, destination))
                self.assertIsNone(self.store.record(NAME))

    def test_a_link_out_of_the_entry_is_refused(self) -> None:
        entry: Path = make_entry(self.root / 'made', NAME)
        (entry / CONTENT_NAME / 'out').symlink_to('/etc/hosts')
        with self.assertRaisesRegex(StoreError, 'outside the entry'):
            write_record(entry, {'name': NAME})

    def test_a_name_cannot_leave_the_store(self) -> None:
        name: str
        for name in ('../x', 'sdk/../../x', '', NAME + '/x'):
            with self.subTest(name=name), self.assertRaises(StoreError):
                self.store.entry(name)

    @unittest.skipIf(os.name == 'nt', 'only a builder takes a lock, and no Windows host builds')
    def test_one_holder_of_a_lock_at_a_time(self) -> None:
        told: list[str] = []

        def waiting() -> None:
            told.append('waiting')
            raise InterruptedError

        with held(self.root / 'lock'):
            with self.assertRaises(InterruptedError), held(self.root / 'lock', waiting):
                self.fail('two holders of one lock')
        self.assertEqual(told, ['waiting'])
        with held(self.root / 'lock', waiting):
            pass


@unittest.skipIf(os.name == 'nt', 'the stand-in for ssh is a shell script')
class StoreTests(Scratch):
    """The shared store over a stand-in for ssh that runs its command here, as ssh joins it, and as a directory."""

    def stores(self) -> list[Store]:
        shell: Path = self.root / 'ssh'
        shell.write_text('#!/bin/sh\nshift\neval "$*"\n', encoding='utf-8')
        shell.chmod(0o755)
        (self.root / 'local store').mkdir(exist_ok=True)
        return [Store('elsewhere:' + str(self.store.root), transport=(str(shell),)), Store(str(self.root / 'local store'))]

    def test_an_entry_goes_there_and_back_unchanged(self) -> None:
        store: Store
        for index, store in enumerate(self.stores()):
            with self.subTest(location=store.location):
                entry: Path = make_entry(self.root / f'made{index}', NAME)
                self.assertEqual(store.present([NAME, OTHER]), set())
                self.assertEqual(store.publish(NAME, entry), 'published')
                self.assertEqual(store.publish(NAME, entry), 'present')
                self.assertEqual(store.present([NAME, OTHER]), {NAME})
                back: Path = self.root / f'back{index}'
                store.fetch(NAME, back)
                self.assertEqual(problems_of(back, NAME), [])
                self.assertEqual(os.readlink(back / CONTENT_NAME / 'lib/liby.a'), 'libx.a')

    def test_a_directory_in_the_store_without_a_record_is_an_error_and_each_publish_has_its_own_incoming(self) -> None:
        store: Store
        for index, store in enumerate(self.stores()):
            with self.subTest(location=store.location):
                entry: Path = make_entry(self.root / f'made{index}', NAME)
                (Path(store.path) / 'entries' / NAME).mkdir(parents=True)
                with self.assertRaisesRegex(StoreError, 'holds no record'):
                    store.publish(NAME, entry)
                self.assertEqual(store.present([NAME]), set())
                (Path(store.path) / 'entries' / NAME).rmdir()
                self.assertEqual(store.publish(NAME, entry), 'published')
                self.assertEqual(list((Path(store.path) / 'incoming').iterdir()), [])

    def test_what_the_store_lacks_is_an_error_here(self) -> None:
        with self.assertRaisesRegex(StoreError, 'rsync at elsewhere'):
            self.stores()[0].fetch(NAME, self.root / 'back')

    def test_nothing_of_apples_sdk_is_even_sent(self) -> None:
        store: Store = self.stores()[0]
        with mock.patch.object(store, 'run') as sent, self.assertRaisesRegex(StoreError, 'stays on its Mac'):
            store.publish(TOOLS, make_entry(self.root / 'made', TOOLS, apple_sdk=True))
        sent.assert_not_called()

    def test_locations(self) -> None:
        self.assertEqual(split_location('build-host:/srv/store'), ('build-host', '/srv/store'))
        self.assertEqual(split_location('/srv/store'), ('', '/srv/store'))
        self.assertEqual(split_location('D:/store'), ('', 'D:/store'))
        location: str
        for location in ('-oProxyCommand=x:/srv', 'build-host:store'):
            with self.subTest(location=location), self.assertRaises(StoreError):
                split_location(location)


def commit_files(checkout: Path, files: dict[str, str]) -> str:
    if not checkout.exists():
        checkout.mkdir(parents=True)
        harness_testing.git(checkout, 'init', '--quiet')
    name: str
    for name in files:
        (checkout / name).parent.mkdir(parents=True, exist_ok=True)
        (checkout / name).write_text(files[name], encoding='utf-8')
    harness_testing.git(checkout, 'add', '-A')
    harness_testing.git(checkout, 'commit', '--quiet', '--allow-empty', '-m', 'fixture')
    return tapeout.git(checkout, 'rev-parse', 'HEAD')


@unittest.skipIf(os.name == 'nt', 'a Windows host builds no entry, and the store is reached with sh and rsync')
class Workspace(Scratch):
    """The four sources, a compiler package, a sysroot and a runtime, and hosts configured over them."""

    def setUp(self) -> None:
        super().setUp()
        sources: Path = self.root / 'sources'
        self.harness: str = commit_files(sources / 'template_harness', {'harness/x': ''})
        self.stxlib: str = commit_files(sources / 'stxlib', {
            'x.hpp': '1', 'src/hosted/macos/api/facts.json': '', 'tools/macos_runtimes/build_runtimes.sh': '',
            'cmake/macos-from-linux.cmake': '', 'cmake/macos-from-linux-rules.cmake': '', 'include/y.hpp': '',
            'tools/windows_libcxx/build_libcxx.sh': '', 'tests/z.cpp': ''})
        self.stx: str = commit_files(sources / 'stx', {'stxlib.lock': self.lock('stxlib', self.stxlib)})
        self.gui_forms: str = commit_files(sources / 'gui_forms', {
            'stx.lock': self.lock('stx', self.stx), 'harness.lock': self.lock('harness', self.harness),
            'tools/cross_runtime.py': '', 'tools/own_runtime.py': '', 'cmake/llvm-windows-msvc.cmake': '',
            'cmake/llvm-windows-msvc-own.cmake': '', 'cmake/llvm-windows-msvc-rules.cmake': '', 'other': ''})
        self.llvm: Path = self.root / 'llvm'
        self.write(self.llvm / 'toolchain.json', '{"release": "23.1.7", "patchset": "p1", "host": "one"}')
        self.write(self.root / 'sysroot/sysroot.json', '{"packages": ["libc6 1"]}')
        self.write(self.root / 'llvm.src.tar.xz', '')
        self.write(self.root / 'runtime/include/c++/v1/vector', 'v')
        self.write(self.root / 'runtime/lib/libc++.a', 'a')
        self.builds: list[str] = []
        self.jobs: list[tuple[Path, tapeout.Job]] = []

    @staticmethod
    def lock(table: str, commit: str) -> str:
        return f'[{table}]\nrepository = "owner/{table}"\ncommit = "{commit}"\n'

    @staticmethod
    def write(path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')

    def config(self, host: str, builder: str = 'one') -> tapeout.Config:
        sources: dict[str, Path] = {name: self.root / 'sources' / name for name in tapeout.SOURCES}
        settings: tapeout.TargetConfig = tapeout.TargetConfig(builder, self.root / 'sysroot', self.root / 'runtime')
        return tapeout.Config(host, str(self.store.root), self.root / ('cache-' + host), 1 << 30, sources, self.llvm,
                              self.root / 'llvm.src.tar.xz', None, {name: settings for name in tapeout.TARGETS})

    def spec(self, config: tapeout.Config, part: str = 'sdk', target: str = 'linux-x64') -> tapeout.Spec:
        return tapeout.spec_of(config, part, target, tapeout.pins_of(config))

    def build(self, config: tapeout.Config, spec: tapeout.Spec, work: Path, job: tapeout.Job) -> Path:
        """The stand-in for build_entry: the same bytes on every host."""
        self.jobs.append((work, job))
        self.builds.append(f'{config.host} {spec.part}')
        entry: Path = work / 'entry'
        remove_tree(entry)
        make_entry(entry, spec.name, apple_sdk=spec.apple_sdk)
        record: dict[str, Any] = read_record(entry)
        record.update(built_by=config.host, source={name: pin.commit for name, pin in spec.pins.items()},
                      made_of=spec.fields)
        write_record(entry, record)
        return entry

    def ensure(self, config: tapeout.Config, options: tapeout.Options = QUICK, target: str = 'linux-x64') -> Path:
        with mock.patch.object(tapeout, 'host_label', return_value='linux-x64'):
            return tapeout.ensure(config, self.spec(config, target=target), options, self.build)


class KeyTests(Workspace):
    def test_the_host_its_paths_and_its_builder_are_not_in_the_key(self) -> None:
        one: tapeout.Spec = self.spec(self.config('one'))
        moved: Path = self.root / 'elsewhere'
        self.write(moved / 'toolchain.json', '{"release": "23.1.7", "patchset": "p1", "host": "two", "files": 1}')
        two: tapeout.Spec = self.spec(replace(self.config('two', 'any'), llvm=moved))
        self.assertEqual(one.name, two.name)
        self.assertNotIn(str(self.root), json.dumps(one.fields))

    def test_everything_that_decides_the_bytes_changes_the_key(self) -> None:
        config: tapeout.Config = self.config('one')
        names: list[str] = [self.spec(config).name, self.spec(config, target='linux-arm64').name,
                            self.spec(config, part='tools').name]
        self.write(self.llvm / 'toolchain.json', '{"release": "23.1.7", "patchset": "p2"}')
        names.append(self.spec(config).name)
        self.write(self.root / 'runtime/lib/libc++.a', 'b')
        names.append(self.spec(config).name)
        self.write(self.root / 'sysroot/sysroot.json', '{"packages": ["libc6 2"]}')
        names.append(self.spec(config).name)
        with mock.patch.object(tapeout, 'RECIPE', tapeout.RECIPE + 1):
            names.append(self.spec(config).name)
        # A new STXlib commit reaches the key through stx's pin and GUI.Forms' alone.
        stxlib: str = commit_files(self.root / 'sources/stxlib', {'x.hpp': '2'})
        self.assertEqual(self.spec(config).name, names[-2])
        stx: str = commit_files(self.root / 'sources/stx', {'stxlib.lock': self.lock('stxlib', stxlib)})
        commit_files(self.root / 'sources/gui_forms', {'stx.lock': self.lock('stx', stx)})
        names.append(self.spec(config).name)
        self.assertEqual(len(set(names)), len(names))

    def test_another_commit_of_the_same_tree_is_the_same_entry(self) -> None:
        before: str = self.spec(self.config('one')).name
        commit_files(self.root / 'sources/gui_forms', {})
        self.assertEqual(self.spec(self.config('one')).name, before)

    def test_a_new_commit_keeps_the_folder_and_anything_else_names_a_new_one(self) -> None:
        config: tapeout.Config = self.config('one')
        first: tapeout.Spec = self.spec(config)
        commit_files(self.root / 'sources/gui_forms', {'other': 'changed'})
        second: tapeout.Spec = self.spec(config)
        self.assertNotEqual(first.name, second.name)
        self.assertEqual(first.folder, second.folder)
        folders: list[str] = [first.folder, self.spec(config, target='linux-arm64').folder,
                              self.spec(config, part='tools').folder]
        self.write(self.llvm / 'toolchain.json', '{"release": "23.1.7", "patchset": "p2"}')
        folders.append(self.spec(config).folder)
        self.write(self.root / 'sysroot/sysroot.json', '{"packages": ["libc6 2"]}')
        folders.append(self.spec(config).folder)
        self.assertEqual(len(set(folders)), len(folders))

    def test_what_the_key_cannot_know_is_an_error(self) -> None:
        config: tapeout.Config = self.config('one')
        (self.llvm / 'toolchain.json').unlink()
        with self.assertRaisesRegex(tapeout.TapeoutError, 'patch set is unknown'):
            self.spec(config)
        with self.assertRaisesRegex(tapeout.TapeoutError, 'fetch it there'):
            tapeout.pins_of(config, '1' * 40)

    def test_each_applications_pin_file_is_read(self) -> None:
        for name, text in (('gui_forms.lock', f'commit = "{"1" * 40}"\n'),
                           ('third_party/gui-forms.lock.json', json.dumps({'commit': '1' * 40})),
                           ('ci/dependencies.json', json.dumps({'revision': '1' * 40}))):
            with self.subTest(name=name):
                app: Path = self.root / name.replace('/', '-')
                self.write(app / name, text)
                self.assertEqual(tapeout.app_pin(app), '1' * 40)
        self.assertEqual(tapeout.app_pin(self.root), '')


class EnsureTests(Workspace):
    def test_the_builder_builds_once_and_every_other_host_inherits(self) -> None:
        self.ensure(self.config('one'))
        self.ensure(self.config('one'))
        content: Path = self.ensure(self.config('two'))
        self.assertEqual(self.builds, ['one tools', 'one sdk'])
        self.assertEqual((content / 'lib/libx.a').read_text(encoding='utf-8'), 'archive')

    def test_a_host_that_is_not_the_builder_stops_and_says_who_is(self) -> None:
        with self.assertRaisesRegex(tapeout.TapeoutError, 'this host does not build linux-x64: one does'):
            self.ensure(self.config('two'))
        with self.assertRaisesRegex(tapeout.TapeoutError, 'names no builder'):
            self.ensure(self.config('two', builder=''))
        self.assertEqual(self.builds, [])

    def test_an_application_never_starts_a_build(self) -> None:
        with self.assertRaisesRegex(tapeout.TapeoutError, 'tapeout.py ensure --part sdk --target linux-x64 first'):
            self.ensure(self.config('one'), tapeout.Options(1, may_build=False))
        self.assertEqual(self.builds, [])

    def test_a_damaged_copy_is_fetched_again(self) -> None:
        config: tapeout.Config = self.config('one')
        content: Path = self.ensure(config)
        (content / 'lib/libx.a').write_text('rotten', encoding='utf-8')
        self.assertEqual((self.ensure(config) / 'lib/libx.a').read_text(encoding='utf-8'), 'archive')
        self.assertEqual(self.builds, ['one tools', 'one sdk'])

    def test_a_damaged_store_is_an_error_and_not_an_entry(self) -> None:
        self.ensure(self.config('one'))
        name: str = self.spec(self.config('one')).name
        (self.store.entry(name) / CONTENT_NAME / 'lib/libx.a').write_text('rotten', encoding='utf-8')
        with self.assertRaisesRegex(StoreError, 'lib/libx.a differs'):
            self.ensure(self.config('two'))
        self.assertFalse(Copies(self.root / 'cache-two').entry(name).exists())

    def test_a_failed_build_leaves_nothing_in_the_store(self) -> None:
        config: tapeout.Config = self.config('one')
        with mock.patch.object(self, 'build', side_effect=tapeout.TapeoutError('no')), \
                self.assertRaisesRegex(tapeout.TapeoutError, '^no$'):
            self.ensure(config)
        self.assertEqual(self.store.listing(), [])

    def test_a_macs_tools_stay_on_the_mac(self) -> None:
        config: tapeout.Config = self.config('mac')
        with mock.patch.object(tapeout, 'host_label', return_value='macos-arm64'):
            spec: tapeout.Spec = self.spec(config, 'tools', 'macos-arm64')
            self.assertTrue(spec.apple_sdk)
            tapeout.ensure(config, spec, QUICK, self.build)
            tapeout.ensure(config, spec, QUICK, self.build)
        self.assertEqual(self.builds, ['mac tools'])
        self.assertEqual(self.store.listing(), [])
        with self.assertRaisesRegex(tapeout.TapeoutError, 'stays on this Mac'):
            tapeout.publish(config, spec)

    def test_a_second_build_on_one_host_waits_at_the_folder_and_takes_the_first_ones_entry(self) -> None:
        config: tapeout.Config = self.config('one')
        spec: tapeout.Spec = self.spec(config)
        self.ensure(config)
        self.builds.clear()
        made: Path = Copies(config.cache).entry(spec.name)
        kept: Path = self.root / 'kept'
        os.replace(made, kept)
        remove_tree(self.store.entry(spec.name))
        waiting: threading.Event = threading.Event()
        found: list[Path] = []

        def heard(text: str) -> None:
            if 'waiting for it' in text:
                waiting.set()

        with mock.patch.object(tapeout, 'say', heard):
            with tapeout.workplace(config, spec):
                second: threading.Thread = threading.Thread(target=lambda: found.append(self.ensure(config)))
                second.start()
                self.assertTrue(waiting.wait(60), 'the second build did not wait at the folder')
                # The first build places its entry before it lets the folder go.
                os.replace(kept, made)
            second.join()
        self.assertEqual(found, [made / CONTENT_NAME])
        self.assertEqual(self.builds, [])


class CompareTests(Workspace):
    def compare(self, text: str) -> dict[str, Any]:
        def build(config: tapeout.Config, spec: tapeout.Spec, work: Path, job: tapeout.Job) -> Path:
            entry: Path = self.build(config, spec, work, job)
            (entry / CONTENT_NAME / 'lib/libx.a').write_text(text, encoding='utf-8')
            generated: dict[str, Any] = {'schema': 1, 'files': {'form.hpp': text}}
            (entry / CONTENT_NAME / tapeout.GENERATED_NAME).write_text(json.dumps(generated), encoding='utf-8')
            write_record(entry, json.loads((entry / RECORD_NAME).read_text(encoding='utf-8')))
            return entry

        config: tapeout.Config = self.config('two')
        with mock.patch.object(tapeout, 'host_label', return_value='linux-x64'):
            return tapeout.compare(config, self.spec(config), QUICK, build)

    def test_equal_and_different_bytes(self) -> None:
        self.ensure(self.config('one'))
        name: str = self.spec(self.config('one')).name
        self.assertEqual(tapeout.compare_report(name, self.compare('archive')),
                         [f'{name}: every file is the same on two and one'])
        found: dict[str, Any] = self.compare('other')
        self.assertEqual((found['files'], found['generated']), (['lib/libx.a'], ['form.hpp']))


class RuntimeTests(Workspace):
    def test_a_gui_forms_commit_builds_the_runtime_again_only_when_it_changes_a_file_of_it(self) -> None:
        config: tapeout.Config = self.config('one')
        checkout: Path = self.root / 'sources/gui_forms'
        for target, own in (('macos-arm64', 'tools/own_runtime.py'), ('windows-x64', 'cmake/llvm-windows-msvc.cmake')):
            with self.subTest(target=target):
                self.builds.clear()
                self.ensure(config, target=target)
                self.assertEqual([name for name in self.builds if 'tools' not in name], ['one runtime', 'one sdk'])
                self.builds.clear()
                commit_files(checkout, {'other': target})
                self.ensure(config, target=target)
                self.assertEqual(self.builds, ['one tools', 'one sdk'])
                self.assertIsNotNone(self.jobs[-1][1].runtime)
                commit_files(checkout, {own: target})
                self.ensure(config, target=target)
                self.assertEqual(self.builds[2:], ['one tools', 'one runtime', 'one sdk'])

    def test_its_build_is_given_exactly_what_its_key_names(self) -> None:
        config: tapeout.Config = self.config('one')
        for target in ('macos-arm64', 'windows-x64'):
            with self.subTest(target=target):
                spec: tapeout.Spec = self.spec(config, 'runtime', target)
                work: Path = self.root / target
                tapeout.place_sources(config, spec, work)
                self.assertNotIn('tree', spec.fields)
                name: str
                objects: dict[str, str]
                for name, objects in spec.fields['sources'].items():
                    found: list[Path] = [path.relative_to(work / name) for path in (work / name).rglob('*')
                                         if path.is_file() and '.git' not in path.relative_to(work / name).parts]
                    self.assertTrue(found)
                    for path in found:
                        self.assertTrue(any(path.is_relative_to(own) for own in objects), path)

    def test_a_runtime_that_is_configured_has_no_entry(self) -> None:
        with self.assertRaisesRegex(tapeout.TapeoutError, 'the configuration names it'):
            self.spec(self.config('one'), 'runtime', 'linux-x64')


# A stand-in for cross_runtime.py: it installs a file named after what the checkout's own_runtime.py says, keeps a
# file in its build folder from one run to the next, and logs one compile a run as Ninja would.
RUNTIME_SCRIPT: str = (
    'import pathlib, sys\n'
    'value = dict(zip(sys.argv[1::2], sys.argv[2::2]))\n'
    'here = pathlib.Path(sys.argv[0]).parent\n'
    'said = (here / "own_runtime.py").read_text()\n'
    'pathlib.Path(value["--prefix"], said + ".txt").write_text(value["--target"])\n'
    'work = pathlib.Path(value["--work"])\n'
    'work.mkdir(parents=True, exist_ok=True)\n'
    'runs = work / "runs"\n'
    'runs.write_text(runs.read_text() + "run\\n" if runs.exists() else "run\\n")\n'
    'log = work / ".ninja_log"\n'
    'count = len(runs.read_text().split())\n'
    'lines = (log.read_text() if log.exists() else "# ninja log v7\\n") + f"1\\t2\\t{count}\\ta.o\\th\\n"\n'
    'lines += "1\\t2\\t1\\tkept.o\\th\\n" if count == 1 else ""\n'
    'log.write_text(lines)\n'
    'probe = work / "CMakeFiles/CMakeScratch/TryCompile-x/.ninja_log"\n'
    'probe.parent.mkdir(parents=True, exist_ok=True)\n'
    'probe.write_text(f"# ninja log v7\\n1\\t2\\t{count}\\tp.o\\th\\n")\n')


class FolderTests(Workspace):
    """A part's folder over two commits, with the real build_entry and a script for the build."""

    def test_a_new_commit_is_built_in_the_kept_folder_and_its_entry_holds_only_what_it_installed(self) -> None:
        checkout: Path = self.root / 'sources/gui_forms'
        commit_files(checkout, {'tools/cross_runtime.py': RUNTIME_SCRIPT, 'tools/own_runtime.py': 'first'})
        config: tapeout.Config = self.config('one')
        with mock.patch.object(tapeout, 'host_label', return_value='linux-x64'):
            first: tapeout.Spec = self.spec(config, 'runtime', 'macos-arm64')
            tapeout.ensure(config, first, QUICK)
            commit_files(checkout, {'tools/own_runtime.py': 'second'})
            second: tapeout.Spec = self.spec(config, 'runtime', 'macos-arm64')
            content: Path = tapeout.ensure(config, second, QUICK)
            lines: list[str] = tapeout.status_lines(config, second.pins)
        self.assertEqual(first.folder, second.folder)
        work: Path = config.cache / 'work' / second.folder
        self.assertEqual((work / 'build/runs').read_text(encoding='utf-8'), 'run\nrun\n')
        self.assertEqual(sorted(path.name for path in content.iterdir()), ['second.txt'])
        self.assertEqual([self.store.record(spec.name)['compiled'] for spec in (first, second)], [2, 1])
        self.assertIn(f'{second.name}: here, built by one', '\n'.join(lines))
        self.assertIn('1 files compiled', '\n'.join(lines))
        self.assertFalse((work / 'entry').exists())

    def test_a_kept_checkout_moves_by_git_and_keeps_what_did_not_change(self) -> None:
        checkout: Path = self.root / 'sources/gui_forms'
        commit_files(checkout, {'kept.txt': 'kept', 'changed.txt': 'one', 'gone.txt': 'gone'})
        config: tapeout.Config = self.config('one')
        work: Path = self.root / 'work'
        tapeout.place_sources(config, self.spec(config), work)
        then: float = time.time() - 3600
        name: str
        for name in ('kept.txt', 'changed.txt'):
            os.utime(work / 'gui_forms' / name, (then, then))
        (work / 'gui_forms/stray.txt').write_text('left by a build', encoding='utf-8')
        (work / 'gui_forms/kept.txt').chmod(0o644)
        harness_testing.git(checkout, 'rm', '--quiet', 'gone.txt')
        commit: str = commit_files(checkout, {'changed.txt': 'two'})
        tapeout.place_sources(config, self.spec(config), work)
        self.assertEqual(tapeout.git(work / 'gui_forms', 'rev-parse', 'HEAD'), commit)
        self.assertEqual((work / 'gui_forms/kept.txt').stat().st_mtime, then)
        self.assertGreater((work / 'gui_forms/changed.txt').stat().st_mtime, then)
        self.assertEqual((work / 'gui_forms/changed.txt').read_text(encoding='utf-8'), 'two')
        self.assertFalse((work / 'gui_forms/gone.txt').exists())
        self.assertFalse((work / 'gui_forms/stray.txt').exists())


class SyncTests(Scratch):
    def test_only_what_differs_is_written_and_what_is_gone_is_removed(self) -> None:
        source: Path = self.root / 'source'
        destination: Path = self.root / 'destination'
        for name, text in (('include/same.hpp', 'same'), ('include/changed.hpp', 'one'), ('include/gone.hpp', 'gone'),
                           ('bin/tool', 'tool')):
            (source / name).parent.mkdir(parents=True, exist_ok=True)
            (source / name).write_text(text, encoding='utf-8')
        (source / 'lib').mkdir()
        (source / 'lib/link.a').symlink_to('../include/same.hpp')
        tapeout.sync_by_content(source, destination)
        then: float = time.time() - 3600
        path: Path
        for path in (destination / 'include').iterdir():
            os.utime(path, (then, then))
        (source / 'include/changed.hpp').write_text('two', encoding='utf-8')
        (source / 'include/gone.hpp').unlink()
        (source / 'lib/link.a').unlink()
        (source / 'lib/link.a').symlink_to('../include/changed.hpp')
        (source / 'bin/tool').chmod(0o755)
        (destination / 'stray').mkdir()
        tapeout.sync_by_content(source, destination)
        self.assertEqual((destination / 'include/same.hpp').stat().st_mtime, then)
        self.assertGreater((destination / 'include/changed.hpp').stat().st_mtime, then)
        self.assertEqual((destination / 'include/changed.hpp').read_text(encoding='utf-8'), 'two')
        self.assertFalse((destination / 'include/gone.hpp').exists())
        self.assertFalse((destination / 'stray').exists())
        self.assertEqual(os.readlink(destination / 'lib/link.a'), '../include/changed.hpp')
        self.assertTrue((destination / 'bin/tool').stat().st_mode & 0o100)

    def test_a_source_that_cannot_be_read_fails_the_copy_and_deletes_nothing(self) -> None:
        source: Path = self.root / 'source'
        destination: Path = self.root / 'destination'
        (source / 'include').mkdir(parents=True)
        (source / 'include/kept.hpp').write_text('kept', encoding='utf-8')
        tapeout.sync_by_content(source, destination)
        (source / 'include').chmod(0)
        self.addCleanup((source / 'include').chmod, 0o755)
        if os.access(source / 'include', os.R_OK):
            self.skipTest('this user reads any folder')
        with self.assertRaisesRegex(tapeout.TapeoutError, 'could not be read'):
            tapeout.sync_by_content(source, destination)
        self.assertTrue((destination / 'include/kept.hpp').is_file())
        (source / 'include').chmod(0o755)
        remove_tree(source)
        with self.assertRaisesRegex(tapeout.TapeoutError, 'is gone'):
            tapeout.sync_by_content(source, destination)
        self.assertTrue((destination / 'include/kept.hpp').is_file())

    def test_what_a_build_compiled_is_counted_from_ninjas_logs_without_cmakes_probes(self) -> None:
        tree: Path = self.root / 'build'
        (tree / 'CMakeFiles/CMakeScratch/TryCompile-x').mkdir(parents=True)
        (tree / 'nested').mkdir()
        (tree / '.ninja_log').write_text('# ninja log v7\n1\t2\t10\ta.o\th\n1\t2\t10\tb.o\th\n1\t2\t10\tlib.a\th\n',
                                         encoding='utf-8')
        (tree / 'CMakeFiles/CMakeScratch/TryCompile-x/.ninja_log').write_text('# ninja log v7\n1\t2\t1\tp.o\th\n',
                                                                               encoding='utf-8')
        before: dict[str, str] = tapeout.ninja_outputs(tree)
        self.assertEqual(tapeout.compiled_since({}, before), 2)
        with (tree / '.ninja_log').open('a', encoding='utf-8') as log:
            log.write('3\t4\t20\ta.o\th\n3\t4\t20\tlib.a\th\n')
        (tree / 'nested/.ninja_log').write_text('# ninja log v7\n1\t2\t30\tc.obj\th\n', encoding='utf-8')
        self.assertEqual(tapeout.compiled_since(before, tapeout.ninja_outputs(tree)), 2)
        self.assertEqual(tapeout.compiles_text({'started': 1.0, 'finished': 61.0, 'compiled': 3}),
                         '60 s, 3 files compiled')


class PruneTests(unittest.TestCase):
    def test_the_cache_drops_the_least_recently_used_and_a_macs_tools_last(self) -> None:
        entries: list[dict[str, Any]] = [{'name': TOOLS, 'bytes': 10, 'used': 1}, {'name': NAME, 'bytes': 10, 'used': 3},
                                         {'name': OTHER, 'bytes': 10, 'used': 2}]
        self.assertEqual(tapeout.beyond_limit(entries, 30), [])
        self.assertEqual(tapeout.beyond_limit(entries, 20), [OTHER])
        self.assertEqual(tapeout.beyond_limit(entries, 5), [OTHER, NAME, TOOLS])

    def test_the_store_keeps_the_newest_of_each_target(self) -> None:
        entries: list[dict[str, Any]] = [{'name': f'{target}{number}', 'part': 'sdk', 'target': target,
                                          'finished': number} for target in ('a', 'b') for number in (1, 2, 3)]
        self.assertEqual(tapeout.beyond_newest(entries, 2), ['a1', 'b1'])


class BuildTests(Workspace):
    def test_a_build_fetches_its_pins_from_the_clones_and_nothing_else(self) -> None:
        config: tapeout.Config = self.config('one')
        work: Path = self.root / 'work'
        spec: tapeout.Spec = self.spec(config)
        tapeout.place_sources(config, spec, work)
        self.assertEqual(tapeout.git(work / 'gui_forms', 'rev-parse', 'HEAD'), self.gui_forms)
        with mock.patch.dict(os.environ, {'CXXFLAGS': '-O0', 'GUI_FORMS_LLVM_RUNTIME': '/x', 'LC_CTYPE': 'UTF-8',
                                          'CMAKE_CXX_COMPILER_LAUNCHER': 'ccache'}):
            environment: dict[str, str] = tapeout.build_environment(config, spec.pins, work)
        name: str
        for name in ('CXXFLAGS', 'GUI_FORMS_LLVM_RUNTIME', 'LC_CTYPE', 'CMAKE_CXX_COMPILER_LAUNCHER'):
            self.assertNotIn(name, environment)
        self.assertEqual(environment['LC_ALL'], 'C')
        commit: str
        for name, commit in (('stx', self.stx), ('stxlib', self.stxlib)):
            clone: Path = self.root / ('fetched-' + name)
            subprocess.run(['git', 'clone', '--quiet', f'https://github.com/owner/{name}.git', str(clone)], check=True,
                           env=environment)
            self.assertEqual(tapeout.git(clone, 'rev-parse', 'HEAD'), commit)
        refused: subprocess.CompletedProcess[str] = subprocess.run(
            ['git', 'ls-remote', 'https://github.com/owner/other.git'], env=environment, capture_output=True, text=True)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("transport 'https' not allowed", refused.stderr)

    def test_a_pin_without_the_cross_builds_is_named(self) -> None:
        harness_testing.git(self.root / 'sources/gui_forms', 'rm', '--quiet', 'tools/cross_runtime.py')
        commit_files(self.root / 'sources/gui_forms', {})
        with self.assertRaisesRegex(tapeout.TapeoutError, 'move the pin'):
            tapeout.check_build_inputs(self.config('one'), self.spec(self.config('one')))

    def test_a_file_that_names_this_machine_is_found(self) -> None:
        self.write(self.root / 'content/lib/cmake/X.cmake', f'set(X "{self.root}/work/lib")')
        self.write(self.root / 'content/lib/libx.a', str(self.root))
        self.assertEqual(tapeout.machine_paths(self.root / 'content', [self.root / 'work']),
                         [f'lib/cmake/X.cmake names {self.root}/work'])


class ConfigTests(Scratch):
    def test_the_example_is_read(self) -> None:
        example: Path = harness_testing.REPOSITORY / 'docs/tapeout.example.toml'
        config: tapeout.Config = tapeout.load_config(example)
        self.assertEqual(sorted(config.sources), sorted(tapeout.SOURCES))
        self.assertTrue(set(config.targets) <= set(tapeout.TARGETS))

    def test_what_is_missing_is_named(self) -> None:
        path: Path = self.root / 'tapeout.toml'
        with self.assertRaisesRegex(tapeout.TapeoutError, 'tapeout.example.toml'):
            tapeout.load_config(path)
        path.write_text('schema = 1\nhost = "one"\n[cache]\npath = "/c"\n', encoding='utf-8')
        with self.assertRaisesRegex(tapeout.TapeoutError, 'store is missing'):
            tapeout.load_config(path)


class CompiledTests(Scratch):
    """The application's proof that it compiled nothing of the toolkit: Ninja's log against its commands."""

    def tree(self, folder: str, sources: tuple[str, ...], logged: tuple[str, ...]) -> None:
        build: Path = self.root / 'app/build' / folder
        build.mkdir(parents=True, exist_ok=True)
        self.commands = getattr(self, 'commands', {})
        self.commands[build] = [{'directory': str(build), 'file': source, 'output': f'{index}.o', 'command': 'clang'}
                                for index, source in enumerate(sources)]
        lines: list[str] = ['# ninja log v7'] + [f'1\t2\t3\t{index}.o\tabc' for index, source in enumerate(sources)
                                                 if source in logged]
        (build / '.ninja_log').write_text('\n'.join(lines) + '\n', encoding='utf-8')

    def check(self) -> int:
        return tapeout_app.check_compiled(self.root / 'app/build', lambda tree: self.commands[tree])

    def toolkit(self, folder: str, *names: str) -> str:
        name: str
        for name in names:
            path: Path = self.root / folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('', encoding='utf-8')
        return str(self.root / folder / 'src/a.cpp')

    def test_an_applications_own_sources_and_the_sdks_pass(self) -> None:
        allocator: str = self.toolkit('entry/gui-forms-sdk', 'include/gui_forms/core.hpp',
                                      'share/GUIForms/program_allocator.cpp')
        self.tree('', ('../src/main.cpp', allocator), ('../src/main.cpp', allocator))
        self.assertEqual(self.check(), 2)

    def test_every_way_in_is_found(self) -> None:
        sources: dict[str, str] = {
            'checkout': self.toolkit('gui_forms', 'CMakeLists.txt', 'include/gui_forms/core.hpp'),
            'stxlib': self.toolkit('stxlib', 'CMakeLists.txt', 'include/stxlib/text.hpp'),
            'stx': self.toolkit('stx', 'stxlib.lock', 'stx_zlib/CMakeLists.txt'),
            'fetched': str(self.root / 'app/build/_deps/gui_forms_stx-src/stx_png/a.cpp')}
        name: str
        source: str
        for name, source in sources.items():
            with self.subTest(way=name):
                self.tree('', ('../src/main.cpp', source), ('../src/main.cpp', source))
                with self.assertRaisesRegex(tapeout.TapeoutError, 'compiled 1 toolkit sources'):
                    self.check()
                # Described by the build but never compiled.
                self.tree('', ('../src/main.cpp', source), ('../src/main.cpp',))
                self.assertEqual(self.check(), 1)
                # Compiled by a build nested in it.
                self.tree('stx-package-build', (source,), (source,))
                with self.assertRaisesRegex(tapeout.TapeoutError, 'toolkit sources'):
                    self.check()
                self.tree('stx-package-build', (), ())

    def test_a_build_without_a_log_proves_nothing(self) -> None:
        (self.root / 'app/build').mkdir(parents=True)
        with self.assertRaisesRegex(tapeout.TapeoutError, 'no .ninja_log'):
            self.check()

    def test_a_toolkit_found_elsewhere_is_refused(self) -> None:
        build: Path = self.root / 'app/build'
        build.mkdir(parents=True)
        (build / 'CMakeCache.txt').write_text('GUIForms_DIR:PATH=/usr/local/lib/cmake/GUIForms\n', encoding='utf-8')
        with self.assertRaisesRegex(tapeout.TapeoutError, 'not from the tapeout'):
            tapeout_app.check_linked(build, self.root / 'entry')


class LinuxNeedsTests(Scratch):
    """A Linux package's dependencies, read from the program and its sysroot on any host."""

    def setUp(self) -> None:
        super().setUp()
        self.libraries: Path = self.root / 'usr/lib/aarch64-linux-gnu'
        self.libraries.mkdir(parents=True)
        name: str
        for name in ('libc.so.6', 'libm.so.6', 'libX11.so.6', 'libatk-1.0.so.0', 'libssl.so.3'):
            (self.libraries / name).write_text('', encoding='utf-8')
        (self.root / 'sysroot.json').write_text(json.dumps({'packages': [
            'libc6 2.39', 'libx11-6:arm64 2:1.8', 'libatk1.0-0t64 2.52', 'libssl3t64 3']}), encoding='utf-8')

    def depends(self, *names: str) -> str:
        return tapeout_app.debian_depends([(list(names), '2.9'), (['libm.so.6'], '2.38')], 'linux-arm64', self.root)

    def test_each_library_is_its_package_and_glibc_has_its_version(self) -> None:
        self.assertEqual(self.depends('libX11.so.6', 'libatk-1.0.so.0', 'libc.so.6'),
                         'libatk1.0-0t64 | libatk1.0-0, libc6 (>= 2.38), libx11-6')

    def test_a_library_no_one_answers_for_is_refused(self) -> None:
        with self.assertRaisesRegex(tapeout.TapeoutError, 'libssl.so.3 is not a library of the system'):
            self.depends('libssl.so.3')
        with self.assertRaisesRegex(tapeout.TapeoutError, 'has no libXi.so.6 of libxi6'):
            self.depends('libXi.so.6')

    def program(self, machine: int) -> Path:
        path: Path = self.root / 'program'
        path.write_bytes(b'\x7fELF' + bytes(14) + machine.to_bytes(2, 'little'))
        return path

    def test_a_program_of_another_architecture_is_refused(self) -> None:
        with self.assertRaisesRegex(tapeout.TapeoutError, 'not a program for linux-arm64'):
            tapeout_app.linux_needs(self.program(0x3E), 'linux-arm64')

    def test_the_listing_is_read(self) -> None:
        listing: str = (' 0x01 (NEEDED)  Shared library: [libc.so.6]\n 0x01 (NEEDED)  Shared library: [libm.so.6]\n'
                        '  0x0010:   Name: GLIBC_2.9  Flags: none  Version: 3\n  0x0020:   Name: GLIBC_2.38  Flags: none\n')
        done: subprocess.CompletedProcess[str] = subprocess.CompletedProcess([], 0, listing, '')
        with mock.patch.object(tapeout_app.subprocess, 'run', return_value=done):
            self.assertEqual(tapeout_app.linux_needs(self.program(0xB7), 'linux-arm64'),
                             (['libc.so.6', 'libm.so.6'], '2.38'))
        done.stdout += ' 0x1d (RUNPATH)  Library runpath: [/build/lib]\n'
        with mock.patch.object(tapeout_app.subprocess, 'run', return_value=done), \
                self.assertRaisesRegex(tapeout.TapeoutError, 'run path'):
            tapeout_app.linux_needs(self.program(0xB7), 'linux-arm64')


class ApplicationTests(Workspace):
    def test_the_build_folder_is_kept_and_a_new_entry_rewrites_only_what_changed(self) -> None:
        root: Path = self.root / 'app'
        commit_files(root, {'gui_forms.lock': f'commit = "{self.gui_forms}"\n'})
        config: tapeout.Config = self.config('one')
        app: tapeout_app.App = tapeout_app.App('sample', root, ('sample',), package=lambda built: [['true']])
        folder: Path = self.root / 'build'
        arguments: Any = tapeout_app.parser_of(app).parse_args(
            ['--target', 'linux-x64', '--build', str(folder), '--no-package'])
        quiet: Any = mock.Mock(return_value='')
        fixed: Path = folder.with_name(folder.name + tapeout_app.FIXED_SUFFIX)
        with mock.patch.multiple(tapeout_app, run_logged=quiet, check_linked=quiet, toolchain_text=quiet,
                                 check_compiled=mock.Mock(return_value=1), binary_tools=quiet), \
                mock.patch.object(tapeout, 'drop_dead_outputs'), \
                mock.patch.object(tapeout, 'load_config', return_value=config), \
                mock.patch.object(tapeout, 'config_path'), \
                mock.patch.object(tapeout, 'host_label', return_value='linux-x64'), mock.patch('builtins.print'):
            with self.assertRaisesRegex(tapeout.TapeoutError, 'there is no sdk-linux-x64'):
                tapeout_app.build(app, arguments)
            tapeout.ensure(config, self.spec(config), QUICK, self.build)
            tapeout_app.build(app, arguments)
            (folder / 'object.o').write_text('built', encoding='utf-8')
            then: float = time.time() - 3600
            os.utime(fixed / 'content/tool', (then, then))
            os.utime(fixed / 'content/lib/libx.a', (then, then))
            # A new GUI.Forms commit, whose entry differs in one file.
            pin: str = commit_files(self.root / 'sources/gui_forms', {'other': 'changed'})
            commit_files(root, {'gui_forms.lock': f'commit = "{pin}"\n'})
            original: Any = self.build

            def changed(config: tapeout.Config, spec: tapeout.Spec, work: Path, job: tapeout.Job) -> Path:
                entry: Path = original(config, spec, work, job)
                (entry / CONTENT_NAME / 'lib/libx.a').write_text('changed', encoding='utf-8')
                write_record(entry, json.loads((entry / RECORD_NAME).read_text(encoding='utf-8')))
                return entry

            tapeout.ensure(config, self.spec(config), QUICK, changed)
            tapeout_app.build(app, arguments)
        self.assertEqual((folder / 'object.o').read_text(encoding='utf-8'), 'built')
        self.assertEqual((fixed / 'content/tool').stat().st_mtime, then)
        self.assertGreater((fixed / 'content/lib/libx.a').stat().st_mtime, then)
        self.assertEqual((fixed / 'content/lib/libx.a').read_text(encoding='utf-8'), 'changed')
        self.assertEqual((folder / tapeout_app.MARKER_NAME).read_text(encoding='utf-8').strip(),
                         self.spec(config).name)

    def test_a_folder_this_tool_did_not_make_is_refused(self) -> None:
        folder: Path = self.root / 'theirs'
        folder.mkdir()
        (folder / 'notes.txt').write_text('mine', encoding='utf-8')
        with self.assertRaisesRegex(tapeout.TapeoutError, 'did not make'):
            tapeout_app.own_folder(folder, NAME)


class SparseTests(Scratch):
    def test_a_kept_sparse_checkout_follows_a_changed_list(self) -> None:
        source: Path = self.root / 'source'
        commit: str = commit_files(source, {'a/x': 'x', 'b/y': 'y', 'c/z': 'z'})
        checkout: Path = self.root / 'checkout'
        listed: tuple[str, ...]
        for listed in (('a',), ('a', 'b'), ('b',)):
            with self.subTest(listed=listed):
                tapeout.check_out(source, checkout, commit, listed)
                found: list[str] = sorted(path.relative_to(checkout).as_posix() for path in checkout.rglob('*')
                                          if path.is_file() and '.git' not in path.relative_to(checkout).parts)
                self.assertEqual(found, sorted({'a': 'a/x', 'b': 'b/y'}[name] for name in listed))


# A small CMake project in two commits. B drops a generated header, renames a source, replaces a resource, turns
# an option's default off and, on a Mac, replaces a bundle's icon (plan-paint.icns beside app-icon.icns).
STANDIN_A: dict[str, str] = {
    'CMakeLists.txt': (
        'cmake_minimum_required(VERSION 3.20)\nproject(standin C)\n'
        'option(STANDIN_EXTRA "an extra output" ON)\n'
        'add_custom_command(OUTPUT gen.h COMMAND ${CMAKE_COMMAND} -E copy ${CMAKE_CURRENT_SOURCE_DIR}/gen.h.in gen.h '
        'DEPENDS gen.h.in)\n'
        'add_custom_command(OUTPUT res/a.txt COMMAND ${CMAKE_COMMAND} -E copy ${CMAKE_CURRENT_SOURCE_DIR}/a.txt '
        'res/a.txt DEPENDS a.txt)\n'
        'add_executable(standin main.c ${CMAKE_CURRENT_BINARY_DIR}/gen.h ${CMAKE_CURRENT_BINARY_DIR}/res/a.txt)\n'
        'target_include_directories(standin PRIVATE ${CMAKE_CURRENT_BINARY_DIR})\n'
        'if(STANDIN_EXTRA)\n  add_custom_command(OUTPUT extra.txt COMMAND ${CMAKE_COMMAND} -E touch extra.txt)\n'
        '  add_custom_target(extra ALL DEPENDS extra.txt)\nendif()\n'
        'if(APPLE)\n  add_executable(bundled MACOSX_BUNDLE program.c plan-paint.icns)\n'
        '  set_source_files_properties(plan-paint.icns PROPERTIES MACOSX_PACKAGE_LOCATION Resources)\nendif()\n'),
    'main.c': '#include "gen.h"\nint main(void) { return GEN; }\n', 'gen.h.in': '#define GEN 0\n', 'a.txt': 'a\n',
    'program.c': 'int main(void) { return 0; }\n', 'plan-paint.icns': 'old icon\n'}
STANDIN_B: dict[str, str] = {
    'CMakeLists.txt': (
        'cmake_minimum_required(VERSION 3.20)\nproject(standin C)\n'
        'option(STANDIN_EXTRA "an extra output" OFF)\n'
        'add_custom_command(OUTPUT res/b.txt COMMAND ${CMAKE_COMMAND} -E copy ${CMAKE_CURRENT_SOURCE_DIR}/b.txt '
        'res/b.txt DEPENDS b.txt)\n'
        'add_executable(standin renamed.c ${CMAKE_CURRENT_BINARY_DIR}/res/b.txt)\n'
        'if(STANDIN_EXTRA)\n  add_custom_command(OUTPUT extra.txt COMMAND ${CMAKE_COMMAND} -E touch extra.txt)\n'
        '  add_custom_target(extra ALL DEPENDS extra.txt)\nendif()\n'
        'if(APPLE)\n  add_executable(bundled MACOSX_BUNDLE program.c app-icon.icns)\n'
        '  set_source_files_properties(app-icon.icns PROPERTIES MACOSX_PACKAGE_LOCATION Resources)\nendif()\n'),
    'renamed.c': 'int main(void) { return 0; }\n', 'b.txt': 'b\n', 'program.c': 'int main(void) { return 0; }\n',
    'app-icon.icns': 'new icon\n'}
# What CMake and Ninja write about a run, not what it built.
BOOKKEEPING: frozenset[str] = frozenset({'.ninja_log', '.ninja_deps', 'CMakeFiles/CMakeConfigureLog.yaml',
                                         'CMakeFiles/CMakeOutput.log', 'CMakeFiles/CMakeError.log'})


@unittest.skipUnless(all(shutil.which(tool) for tool in ('cmake', 'ninja', 'cc')), 'needs CMake, Ninja and cc')
class KeptTreeTests(Scratch):
    """The class of a kept build directory holding what a fresh one would not: whatever a kept tree holds after
    commit A and then B, a fresh tree of B holds the same files."""

    def source(self, files: dict[str, str]) -> Path:
        source: Path = self.root / 'source'
        if source.exists():
            remove_tree(source)
        source.mkdir()
        name: str
        for name in files:
            (source / name).write_text(files[name], encoding='utf-8')
        return source

    def build(self, source: Path, tree: Path) -> None:
        # As tapeout_app.build configures a kept tree.
        tapeout.forget_configuration(tree)
        subprocess.run(['cmake', '-S', str(source), '-B', str(tree), '-G', 'Ninja'], check=True, capture_output=True)
        tapeout.drop_dead_outputs(tree)
        subprocess.run(['cmake', '--build', str(tree)], check=True, capture_output=True)

    @staticmethod
    def files(tree: Path) -> set[str]:
        return {path.relative_to(tree).as_posix() for path in tree.rglob('*')
                if (path.is_file() or path.is_symlink()) and path.relative_to(tree).as_posix() not in BOOKKEEPING}

    def test_a_kept_tree_after_a_and_b_holds_what_a_fresh_tree_of_b_holds(self) -> None:
        kept: Path = self.root / 'kept'
        self.build(self.source(STANDIN_A), kept)
        self.assertTrue((kept / 'gen.h').is_file() and (kept / 'extra.txt').is_file())
        source: Path = self.source(STANDIN_B)
        self.build(source, kept)
        fresh: Path = self.root / 'fresh'
        self.build(source, fresh)
        self.assertEqual(sorted(self.files(kept) - self.files(fresh)), [])
        self.assertEqual(sorted(self.files(fresh) - self.files(kept)), [])
        name: str
        for name in ('gen.h', 'res/a.txt', 'extra.txt', 'bundled.app/Contents/Resources/plan-paint.icns'):
            self.assertFalse((kept / name).exists(), name)


class CheckoutTests(Workspace):
    def test_the_checkout_is_at_the_entrys_commit_whatever_the_clone_is_at(self) -> None:
        commit_files(self.root / 'sources/gui_forms', {'later': ''})
        built: Any = mock.Mock(commits={'gui_forms': self.gui_forms}, sources={'gui_forms': self.root / 'sources/gui_forms'})
        folder: Path = tapeout_app.place_checkout(built, 'gui_forms', self.root / 'docs')
        self.assertEqual(tapeout.git(folder, 'rev-parse', 'HEAD'), self.gui_forms)
        self.assertFalse((folder / 'later').exists())
        self.assertEqual(tapeout_app.place_checkout(built, 'gui_forms', folder), folder)


class MacosTests(Scratch):
    """A macOS application against the shared SDK: each condition it must meet, broken in turn."""

    def check(self, compiler: str = 'p1', minimum: str = '14.0', headers: str = '', declarations: str = '') -> None:
        content: Path = self.root / 'content'
        build: Path = self.root / 'build'
        build.mkdir(exist_ok=True)
        (build / 'CMakeCache.txt').write_text(f'CMAKE_OSX_DEPLOYMENT_TARGET:STRING={minimum}\n', encoding='utf-8')
        folders: tuple[str, str] = (headers or str(content / 'runtime/include/c++/v1'), declarations or str(
            content / 'toolchain/stxlib/src/hosted/macos/api/include'))
        flags: str = ' '.join(f'-isystem "{folder}"' for folder in folders)
        record: dict[str, Any] = {'made_of': {'compiler': {'release': '23', 'patchset': 'p1'}, 'minimum_system': '14.0'}}
        tapeout_app.check_macos(build, content, record, {'release': '23', 'patchset': compiler}, lambda tree: [
            {'directory': str(build), 'file': 'a.mm', 'output': 'a.o', 'command': f'clang++ {flags} -c a.mm'}])

    def test_each_mismatch_is_refused(self) -> None:
        self.check()
        fields: dict[str, str]
        message: str
        for fields, message in (({'compiler': 'p2'}, 'the compiler is'), ({'minimum': '13.0'}, 'deployment target'),
                                ({'headers': '/usr/include/c++/v1'}, "the entry's libc\\+\\+"),
                                ({'declarations': '/MacOSX.sdk/usr/include'}, "the entry's declarations")):
            with self.subTest(fields=fields), self.assertRaisesRegex(tapeout.TapeoutError, message):
                self.check(**fields)

    def test_a_program_imports_only_known_symbols_of_the_minimum_system(self) -> None:
        known: dict[str, str] = {'_stat': '/usr/lib/libSystem.B.dylib', '_new_wait': '/usr/lib/libSystem.B.dylib'}
        lines: dict[str, str] = {
            '                 (undefined) external _stat (from libSystem)': '',
            '                 (undefined) weak external _new_wait (from libSystem)': '',
            '                 (undefined) external _new_wait (from libSystem)': '_new_wait is newer than',
            '                 (undefined) external _mystery (from libSystem)': '_mystery is not in the table',
            '0000000100000000 (__TEXT,__text) external _main': ''}
        line: str
        problem: str
        for line, problem in lines.items():
            with self.subTest(line=line):
                found: list[str] = tapeout_app.macos_import_problems(line + '\n', known, {'_new_wait'})
                self.assertEqual(len(found), 1 if problem else 0)
                self.assertTrue(not problem or found[0].startswith(problem))

    def test_only_finished_programs_are_read(self) -> None:
        head: bytes = macos_worker.MACH_O_64 + bytes(8)
        name: str
        data: bytes
        for name, data in (('A.app/Contents/MacOS/A', head + tapeout_app.MH_EXECUTE), ('tool', head + tapeout_app.MH_EXECUTE),
                           ('a.o', head + b'\x01\x00\x00\x00'), ('CMakeFiles/probe', head + tapeout_app.MH_EXECUTE),
                           ('notes.txt', b'text')):
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_bytes(data)
        self.assertEqual([path.name for path in tapeout_app.macos_programs(self.root)], ['A', 'tool'])

    def test_an_entry_holds_all_the_toolchain_file_of_a_build_names(self) -> None:
        work: Path = self.root / 'work'
        content: Path = self.root / 'content'
        name: str
        for name in ('stxlib/LICENSE', 'stxlib/cmake/macos-from-linux.cmake', 'stxlib/cmake/macos-from-linux-rules.cmake',
                     'stxlib/tools/macos_api/link_by_name.py', 'stxlib/src/hosted/macos/api/install_names.json',
                     'stxlib/src/hosted/macos/api/GENERATION.json', 'stxlib/src/hosted/macos/api/facts.json',
                     'stxlib/src/hosted/macos/api/include/stxmac/system.h',
                     'stxlib/src/hosted/macos/api/frameworks/AppKit.framework/AppKit.txt', 'gui_forms/cmake/llvm.cmake',
                     'template_harness/harness/cmake/llvm.cmake', 'template_harness/harness/pinned_lld.py',
                     'template_harness/harness/toolchain.lock', 'build/runtime/lib/libc++.a', 'build/generated.json'):
            (work / name).parent.mkdir(parents=True, exist_ok=True)
            (work / name).write_text(name, encoding='utf-8')
        content.mkdir()
        spec: Any = mock.Mock(target='macos-arm64')
        tapeout.assemble_sdk(mock.Mock(), spec, work, content)
        stxlib: Path = content / 'toolchain/stxlib'
        self.assertTrue((stxlib / 'src/hosted/macos/api/include/stxmac/system.h').is_file())
        self.assertTrue((stxlib / 'src/hosted/macos/api/facts.json').is_file())
        text: str = tapeout_app.toolchain_text('macos-arm64', content, Path('/llvm/bin'), None)
        self.assertIn(f'include([==[{(stxlib / "cmake/macos-from-linux.cmake").as_posix()}]==])', text)
        self.assertIn(f'set(STXMAC_RUNTIMES_PREFIX [==[{(content / "runtime").as_posix()}]==])', text)
        self.assertNotIn('llvm.cmake', text)


if __name__ == '__main__':
    unittest.main()
