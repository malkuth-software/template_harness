"""Unit tests for tapeout.py, tapeout_store.py and tapeout_app.py: local repositories stand in for the sources, a
function for the build and a shell for ssh (no network, no compiler)."""
from __future__ import annotations
from dataclasses import replace
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from typing import Any
import unittest
from unittest import mock

import harness_testing
import tapeout
import macos_package
import macos_worker
import tapeout_app
from tapeout_store import (CONTENT_NAME, RECORD_NAME, Client, Store, StoreError, pack, problems_of, read_record,
                           split_location, write_record)

NAME: str = 'sdk-linux-x64-' + 'a' * 24
OTHER: str = 'sdk-linux-x64-' + 'b' * 24
TOOLS: str = 'tools-macos-arm64-' + 'c' * 24
QUICK: tapeout.Options = tapeout.Options(1, stale=5.0, beat=0.05, wait=0.02)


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


def packed(entry: Path) -> io.BytesIO:
    stream: io.BytesIO = io.BytesIO()
    pack(entry, stream)
    stream.seek(0)
    return stream


class Scratch(unittest.TestCase):
    def setUp(self) -> None:
        directory: tempfile.TemporaryDirectory[str] = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root: Path = Path(directory.name).resolve()
        self.store: Store = Store(self.root / 'store')

    def age(self, name: str, seconds: float) -> None:
        """Make the claim on name look last heard from that long ago."""
        then: float = time.time() - seconds
        os.utime(self.store.claim_file(name), (then, then))


class ClaimTests(Scratch):
    def test_one_host_holds_a_claim_and_the_next_learns_who(self) -> None:
        self.assertEqual(self.store.claim(NAME, 'one', 60)['state'], 'claimed')
        second: dict[str, Any] = self.store.claim(NAME, 'two', 60)
        self.assertEqual((second['state'], second['host']), ('held', 'one'))
        self.assertAlmostEqual(second['started'], time.time(), delta=30)

    def test_a_claim_not_heard_from_is_taken_over_and_its_holder_can_do_nothing_more(self) -> None:
        first: str = self.store.claim(NAME, 'one', 60)['token']
        self.age(NAME, 61)
        second: dict[str, Any] = self.store.claim(NAME, 'two', 60)
        self.assertEqual((second['state'], second['took_over']), ('claimed', 'one'))
        self.assertEqual(self.store.beat(NAME, first), {'state': 'lost'})
        self.assertEqual(self.store.release(NAME, first), {'state': 'lost'})
        entry: Path = make_entry(self.root / 'late', NAME)
        self.assertEqual(self.store.publish(NAME, first, packed(entry)), {'state': 'lost'})
        self.assertIsNone(self.store.record(NAME))
        self.assertEqual(self.store.publish(NAME, second['token'], packed(entry)), {'state': 'published'})

    def test_a_beat_keeps_a_claim_and_a_release_gives_it_up(self) -> None:
        token: str = self.store.claim(NAME, 'one', 60)['token']
        self.age(NAME, 59)
        self.store.beat(NAME, token)
        self.assertLess(self.store.read_claim(NAME)['age'], 30)
        self.store.release(NAME, token)
        self.assertEqual(self.store.claim(NAME, 'two', 60)['took_over'], None)

    def test_an_unreadable_claim_or_one_from_the_future_does_not_hold_for_ever(self) -> None:
        self.store.claim(NAME, 'one', 60)
        self.age(NAME, -3600)
        self.assertEqual(self.store.claim(NAME, 'two', 60)['state'], 'claimed')
        self.store.claim_file(NAME).write_text('{', encoding='utf-8')
        self.assertEqual(self.store.claim(NAME, 'three', 60)['state'], 'claimed')

    def test_two_processes_never_both_get_a_claim(self) -> None:
        script: str = ('import sys, pathlib; sys.path.insert(0, sys.argv[1]); import tapeout_store as s; '
                       'print(s.Store(pathlib.Path(sys.argv[2])).claim(sys.argv[3], sys.argv[4], 60)["state"])')
        processes: list[subprocess.Popen[str]] = [
            subprocess.Popen([sys.executable, '-B', '-c', script, str(harness_testing.HARNESS), str(self.store.root),
                              NAME, f'host{index}'], stdout=subprocess.PIPE, text=True) for index in range(6)]
        states: list[str] = [process.communicate()[0].strip() for process in processes]
        self.assertEqual(sorted(states), ['claimed'] + ['held'] * 5)


class EntryTests(Scratch):
    def publish(self, name: str = NAME, **fields: Any) -> None:
        token: str = self.store.claim(name, 'one', 60)['token']
        entry: Path = make_entry(self.root / ('made-' + name), name, **fields)
        self.assertEqual(self.store.publish(name, token, packed(entry)), {'state': 'published'})

    def test_what_is_published_is_what_was_built(self) -> None:
        self.publish()
        self.assertEqual(problems_of(self.store.entry(NAME), NAME), [])
        self.assertEqual(self.store.claim(NAME, 'two', 60), {'state': 'entry'})
        content: Path = self.store.entry(NAME) / CONTENT_NAME
        self.assertTrue((content / 'tool').stat().st_mode & 0o100)
        self.assertEqual(os.readlink(content / 'lib/liby.a'), 'libx.a')

    def test_a_transfer_that_breaks_off_leaves_no_entry(self) -> None:
        token: str = self.store.claim(NAME, 'one', 60)['token']
        whole: bytes = packed(make_entry(self.root / 'made', NAME)).getvalue()
        length: int
        for length in (0, 700, len(whole) // 2):
            with self.subTest(length=length), self.assertRaises(StoreError):
                self.store.publish(NAME, token, io.BytesIO(whole[:length]))
            self.assertIsNone(self.store.record(NAME))
            self.assertEqual(list((self.store.root / 'incoming').glob('*')), [])

    def test_a_directory_without_its_whole_record_is_no_entry_and_gives_way(self) -> None:
        self.publish()
        record: Path = self.store.entry(NAME) / RECORD_NAME
        text: str = record.read_text(encoding='utf-8')
        damaged: str
        for damaged in ('', text[:100], text.replace('"built_by": "one"', '"built_by": "two"')):
            with self.subTest(length=len(damaged)):
                record.write_text(damaged, encoding='utf-8')
                self.assertIsNone(self.store.record(NAME))
        token: str = self.store.claim(NAME, 'two', 60)['token']
        again: Path = make_entry(self.root / 'again', NAME)
        self.assertEqual(self.store.publish(NAME, token, packed(again)), {'state': 'published'})
        self.assertEqual(problems_of(self.store.entry(NAME), NAME), [])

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
                token: str = self.store.claim(NAME, 'one', 0)['token']
                with self.assertRaisesRegex(StoreError, 'arrived damaged'):
                    self.store.publish(NAME, token, packed(entry))

    def test_a_link_out_of_the_entry_is_refused(self) -> None:
        entry: Path = make_entry(self.root / 'made', NAME)
        (entry / CONTENT_NAME / 'out').symlink_to('/etc/hosts')
        with self.assertRaisesRegex(StoreError, 'outside the entry'):
            write_record(entry, {'name': NAME})

    def test_the_shared_store_takes_nothing_built_against_apples_sdk(self) -> None:
        value: Any
        for value in (True, None):
            with self.subTest(value=value):
                entry: Path = make_entry(self.root / f'apple-{value}', TOOLS, apple_sdk=value)
                token: str = self.store.claim(TOOLS, 'one', 0)['token']
                with self.assertRaisesRegex(StoreError, "Apple's SDK"):
                    self.store.publish(TOOLS, token, packed(entry))
        cache: Store = Store(self.root / 'cache', shared=False)
        token = cache.claim(TOOLS, 'one', 60)['token']
        self.assertEqual(cache.publish(TOOLS, token, packed(entry))['state'], 'published')

    def test_the_shared_store_takes_no_trial(self) -> None:
        name: str = tapeout.TRIAL_PREFIX + NAME
        entry: Path = make_entry(self.root / 'trial', name)
        write_record(entry, dict(read_record(entry) or {}, trial=True))
        token: str = self.store.claim(name, 'one', 60)['token']
        with self.assertRaisesRegex(StoreError, 'is a trial'):
            self.store.publish(name, token, packed(entry))

    def test_a_name_cannot_leave_the_store(self) -> None:
        name: str
        for name in ('../x', 'sdk/../../x', '', NAME + '/x'):
            with self.subTest(name=name), self.assertRaises(StoreError):
                self.store.claim(name, 'one', 60)

    def test_sweeping_keeps_an_upload_whose_claim_lives(self) -> None:
        token: str = self.store.claim(NAME, 'one', 60)['token']
        live: Path = self.store.root / 'incoming' / f'{NAME}.{token}'
        dead: Path = self.store.root / 'incoming' / (NAME + '.' + '0' * 32)
        live.mkdir(parents=True)
        dead.mkdir()
        self.store.sweep()
        self.assertEqual((live.exists(), dead.exists()), (True, False))


@unittest.skipIf(os.name == 'nt', 'the stand-in for ssh is a shell script')
class ClientTests(Scratch):
    """The program sent to where the store is, over a stand-in for ssh that runs its command here."""

    def client(self) -> Client:
        shell: Path = self.root / 'ssh'
        python: str = f'python3() {{ "{sys.executable}" "$@"; }}\n'
        shell.write_text('#!/bin/sh\nshift\n' + python + 'eval "$1"\n', encoding='utf-8')
        shell.chmod(0o755)
        return Client('elsewhere:' + str(self.store.root), transport=(str(shell),))

    def test_an_entry_goes_there_and_back_unchanged(self) -> None:
        for client in (self.client(), Client(str(self.root / 'local store'))):
            with self.subTest(location=client.location):
                entry: Path = make_entry(self.root / ('made' + str(len(client.location))), NAME)
                token: str = client.claim(NAME, 'one', 60)['token']
                self.assertEqual(client.beat(NAME, token), {'state': 'claimed'})
                self.assertEqual(client.publish(NAME, token, entry), {'state': 'published'})
                back: Path = self.root / ('back' + str(len(client.location)))
                back.mkdir()
                client.fetch(NAME, back)
                self.assertEqual(problems_of(back, NAME), [])
                self.assertEqual(client.note(NAME, 'two', '{"files": []}'), {'state': 'noted'})
                self.assertEqual(client.listing()['comparisons'], {NAME: {'two': {'files': []}}})

    def test_a_refusal_there_is_an_error_here(self) -> None:
        with self.assertRaisesRegex(StoreError, 'the store has no'):
            self.client().fetch(NAME, self.root)

    def test_nothing_of_apples_sdk_is_even_sent(self) -> None:
        client: Client = self.client()
        with mock.patch.object(client, 'run') as sent, self.assertRaisesRegex(StoreError, 'stays on this Mac'):
            client.publish(TOOLS, '0' * 32, make_entry(self.root / 'made', TOOLS, apple_sdk=True))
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
        self.assertFalse((self.root / 'cache-one/work/sdk-linux-x64').exists())

    def test_a_host_that_is_not_the_builder_stops_and_says_who_is(self) -> None:
        with self.assertRaisesRegex(tapeout.TapeoutError, 'this host does not build linux-x64: one does'):
            self.ensure(self.config('two'))
        with self.assertRaisesRegex(tapeout.TapeoutError, 'names no builder'):
            self.ensure(self.config('two', builder=''))
        self.assertEqual(self.builds, [])

    def test_an_application_never_starts_a_build(self) -> None:
        with self.assertRaisesRegex(tapeout.TapeoutError, 'tapeout.py ensure --part sdk --target linux-x64 first'):
            self.ensure(self.config('one'), replace(QUICK, may_build=False))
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
        self.assertFalse(Store(self.root / 'cache-two', shared=False).entry(name).exists())

    def test_a_host_waits_for_the_one_that_is_building(self) -> None:
        config: tapeout.Config = self.config('two', builder='any')
        spec: tapeout.Spec = self.spec(config)
        token: str = self.store.claim(spec.name, 'one', 60)['token']
        waits: list[float] = []

        def finish(seconds: float) -> None:
            waits.append(seconds)
            if len(waits) == 3:
                entry: Path = self.build(self.config('one'), spec, self.root / 'by-one', tapeout.Job(1))
                self.store.publish(spec.name, token, packed(entry))

        with mock.patch.object(tapeout.time, 'sleep', finish):
            self.ensure(config, replace(QUICK, stale=60.0))
        self.assertEqual(self.builds, ['one sdk'])
        self.assertEqual(len(waits), 3)

    def test_a_dead_builders_claim_is_taken_over(self) -> None:
        config: tapeout.Config = self.config('two', builder='any')
        name: str = self.spec(config).name
        self.store.claim(name, 'one', 60)
        self.age(name, 3600)
        self.ensure(config)
        self.assertEqual(self.builds, ['two tools', 'two sdk'])
        self.assertEqual(self.store.record(name)['built_by'], 'two')

    def test_a_failed_build_gives_its_claim_back(self) -> None:
        config: tapeout.Config = self.config('one')
        with mock.patch.object(self, 'build', side_effect=tapeout.TapeoutError('no')), \
                self.assertRaisesRegex(tapeout.TapeoutError, '^no$'):
            self.ensure(config)
        self.assertEqual(self.store.listing()['claims'], [])

    def test_a_macs_tools_stay_on_the_mac(self) -> None:
        config: tapeout.Config = self.config('mac')
        with mock.patch.object(tapeout, 'host_label', return_value='macos-arm64'):
            spec: tapeout.Spec = self.spec(config, 'tools', 'macos-arm64')
            self.assertTrue(spec.apple_sdk)
            tapeout.ensure(config, spec, QUICK, self.build)
            tapeout.ensure(config, spec, QUICK, self.build)
        self.assertEqual(self.builds, ['mac tools'])
        self.assertEqual(self.store.listing()['entries'], [])


class CompareTests(Workspace):
    def compare(self, text: str) -> dict[str, Any]:
        def build(config: tapeout.Config, spec: tapeout.Spec, work: Path, job: tapeout.Job) -> Path:
            entry: Path = self.build(config, spec, work, job)
            (entry / CONTENT_NAME / 'lib/libx.a').write_text(text, encoding='utf-8')
            generated: dict[str, Any] = {'schema': 1, 'files': {'form.hpp': text}}
            (entry / CONTENT_NAME / tapeout.GENERATED_NAME).write_text(json.dumps(generated), encoding='utf-8')
            write_record(entry, read_record(entry) or json.loads((entry / RECORD_NAME).read_text(encoding='utf-8')))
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
        self.assertEqual(self.store.listing()['comparisons'][name]['two']['files'], ['lib/libx.a'])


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
                tapeout.place_runtime_sources(config, spec, work)
                self.assertNotIn('trees', spec.fields)
                name: str
                objects: dict[str, str]
                for name, objects in spec.fields['sources'].items():
                    found: list[Path] = [path.relative_to(work / name) for path in (work / name).rglob('*')
                                         if path.is_file() and '.git' not in path.relative_to(work / name).parts]
                    self.assertTrue(found)
                    for path in found:
                        self.assertTrue(any(path.is_relative_to(own) for own in objects), path)

    def test_a_build_runs_in_its_checkout_and_is_stored_with_its_counts(self) -> None:
        # A stand-in for the script, which reports one compile as ccache would.
        script: str = ('import os, pathlib, sys\n'
                       'value = dict(zip(sys.argv[1::2], sys.argv[2::2]))\n'
                       'pathlib.Path(value["--prefix"], "a.txt").write_text(value["--target"])\n'
                       'log = os.environ.get("CCACHE_STATSLOG")\n'
                       'log and pathlib.Path(log).write_text("# a.cpp\\npreprocessed_cache_hit\\n")\n')
        commit_files(self.root / 'sources/gui_forms', {'tools/cross_runtime.py': script})
        self.write(self.root / 'bin/ccache', '#!/bin/sh\necho "ccache version 4.12.3"\n')
        (self.root / 'bin/ccache').chmod(0o755)
        config: tapeout.Config = self.config('one')
        spec: tapeout.Spec = self.spec(config, 'runtime', 'macos-arm64')
        with mock.patch.dict(os.environ, {'PATH': f'{self.root}/bin{os.pathsep}{os.environ["PATH"]}'}), \
                mock.patch.object(tapeout, 'host_label', return_value='linux-x64'):
            content: Path = tapeout.ensure(config, spec, QUICK)
            lines: list[str] = tapeout.status_lines(config, spec.pins)
        self.assertEqual((content / 'a.txt').read_text(encoding='utf-8'), 'macos-arm64')
        self.assertEqual(self.store.record(spec.name)['compiles'], {'compiled': 0, 'from_cache': 1})
        self.assertIn('0 files compiled, 1 from the compiler cache', '\n'.join(lines))
        self.assertEqual([path.name for path in (config.cache / 'work').iterdir()], ['runtime-macos-arm64.lock'])

    def test_a_runtime_that_is_configured_has_no_entry(self) -> None:
        with self.assertRaisesRegex(tapeout.TapeoutError, 'the configuration names it'):
            self.spec(self.config('one'), 'runtime', 'linux-x64')


# What ccache 4.12.3 writes to its statistics log for a miss, a hit, a filled entry, a file it cannot cache, a link
# and one of CMake's probes.
STATISTICS: str = '''# /w/a.cpp
cache_miss
local_storage_miss
preprocessed_cache_miss
# /w/b.cpp
local_storage_hit
preprocessed_cache_hit
# /w/c.cpp
local_storage_write
recache
# /w/d.cpp
unsupported_compiler_option
# a.o
called_for_link
# /w/CMakeFiles/CMakeScratch/TryCompile-x/p.cpp
cache_miss
'''


@unittest.skipIf(os.name == 'nt', 'the stand-in for ccache is a shell script, and a Windows host builds no entry')
class CompilerCacheTests(Workspace):
    def setUp(self) -> None:
        super().setUp()
        self.program: Path = self.root / 'bin/ccache'
        self.release('4.12.3')
        self.program.chmod(0o755)
        patched: Any = mock.patch.dict(os.environ, {'PATH': f'{self.program.parent}{os.pathsep}{os.environ["PATH"]}'})
        patched.start()
        self.addCleanup(patched.stop)
        self.warm: bool = False
        self.differs: bool = False
        self.broken: bool = False

    def release(self, version: str) -> None:
        self.write(self.program, f'#!/bin/sh\necho "ccache version {version}"\n')

    def build(self, config: tapeout.Config, spec: tapeout.Spec, work: Path, job: tapeout.Job) -> Path:
        """A build whose cache is cold until the first one filled it."""
        entry: Path = super().build(config, spec, work, job)
        hit: bool = self.warm and not self.broken and job.cache == tapeout.CACHE_READ
        self.warm = self.warm or job.cache != tapeout.CACHE_OFF
        if self.differs and job.cache == tapeout.CACHE_OFF:
            (entry / CONTENT_NAME / 'lib/libx.a').write_text('other', encoding='utf-8')
        record: dict[str, Any] = json.loads((entry / RECORD_NAME).read_text(encoding='utf-8'))
        record['compiles'] = {'compiled': 0 if hit else 7, 'from_cache': 7 if hit else 0}
        write_record(entry, record)
        return entry

    def check(self, config: tapeout.Config) -> dict[str, Any]:
        with mock.patch.object(tapeout, 'host_label', return_value='linux-x64'):
            return tapeout.compare_cache(config, self.spec(config), QUICK, self.build)

    def modes(self) -> list[str]:
        result: list[str] = [job.cache for _, job in self.jobs]
        self.jobs.clear()
        return result

    def test_an_entry_takes_from_the_cache_only_after_the_check_has_passed(self) -> None:
        config: tapeout.Config = self.config('one')
        spec: tapeout.Spec = self.spec(config)
        self.ensure(config)
        self.assertEqual(self.modes(), ['fill', 'fill'])
        self.warm = False
        found: dict[str, Any] = self.check(config)
        self.assertEqual(self.modes(), ['read', 'read', 'off'])
        self.assertIn('is the same with 7 files from the compiler cache',
                      tapeout.compare_cache_report(spec.name, found)[0])
        self.assertEqual(tapeout.cache_mode(config, spec), 'read')
        # Each part and target passes for itself, and for the ccache it was checked with.
        self.assertEqual(tapeout.cache_mode(config, self.spec(config, 'tools')), 'fill')
        self.release('4.13')
        self.assertEqual(tapeout.cache_mode(config, spec), 'fill')

    def test_a_trial_reads_the_unchecked_cache_and_never_stands_for_the_real_entry(self) -> None:
        config: tapeout.Config = self.config('one')
        spec: tapeout.Spec = self.spec(config, target='macos-arm64')
        trial: tapeout.Spec = replace(spec, trial=True)
        with mock.patch.object(tapeout, 'host_label', return_value='linux-x64'):
            with self.assertRaisesRegex(tapeout.TapeoutError, '--target macos-arm64 --trial first'):
                tapeout.ensure(config, trial, replace(QUICK, may_build=False), self.build)
            content: Path = tapeout.ensure(config, trial, QUICK, self.build)
            self.assertEqual(self.modes(), ['read'] * 3)
            self.assertTrue(content.parent.name.startswith('trial-sdk-macos-arm64-'))
            self.assertEqual(self.store.listing()['entries'], [])
            with self.assertRaisesRegex(tapeout.TapeoutError, 'is a trial'):
                tapeout.publish(config, trial, QUICK)
            # An ordinary build makes its own parts, in the same folders; a trial then uses the real entry.
            real: Path = tapeout.ensure(config, spec, QUICK, self.build)
            self.assertEqual(self.modes(), ['fill'] * 3)
            self.assertNotEqual(real, content)
            self.assertEqual(tapeout.ensure(config, trial, QUICK, self.build), real)

    def test_a_difference_withdraws_the_check_and_keeps_both_builds(self) -> None:
        config: tapeout.Config = self.config('one')
        spec: tapeout.Spec = self.spec(config)
        self.check(config)
        self.differs = True
        found: dict[str, Any] = self.check(config)
        self.assertEqual(found['files'], ['lib/libx.a'])
        self.assertEqual(tapeout.cache_mode(config, spec), 'fill')
        kept: list[str] = [path.name for path in (config.cache / 'work').iterdir() if path.name.startswith('compare-')]
        self.assertEqual(sorted(kept), ['compare-' + spec.name, 'compare-' + spec.name + '-cached'])

    def test_a_cache_that_supplies_nothing_proves_nothing(self) -> None:
        self.broken = True
        with self.assertRaisesRegex(tapeout.TapeoutError, 'took nothing from the compiler cache'):
            self.check(self.config('one'))

    def test_every_commit_is_built_in_one_folder_by_one_build_at_a_time(self) -> None:
        config: tapeout.Config = self.config('one')
        self.ensure(config)
        commit_files(self.root / 'sources/gui_forms', {'other': '2'})
        self.ensure(config)
        self.assertEqual([work for work, _ in self.jobs][:2], [work for work, _ in self.jobs][2:])
        spec: tapeout.Spec = self.spec(config)
        waited: list[float] = []

        def stop(seconds: float) -> None:
            waited.append(seconds)
            raise InterruptedError

        with tapeout.workplace(config, spec):
            with mock.patch.object(tapeout.time, 'sleep', side_effect=stop), \
                    self.assertRaises(InterruptedError):
                with tapeout.workplace(config, spec):
                    self.fail('two builds in one folder')
        self.assertEqual(len(waited), 1)
        with tapeout.workplace(config, spec):
            pass

    def test_the_callers_ccache_and_locale_do_not_reach_a_build(self) -> None:
        config: tapeout.Config = self.config('one')
        work: Path = self.root / 'work'
        work.mkdir()
        with mock.patch.dict(os.environ, {'CCACHE_SLOPPINESS': 'time_macros', 'CCACHE_DIR': '/x', 'LC_CTYPE': 'UTF-8',
                                          'CMAKE_CXX_COMPILER_LAUNCHER': 'other'}):
            environment: dict[str, str] = tapeout.build_environment(config, tapeout.pins_of(config), work,
                                                                    tapeout.CACHE_FILL)
        found: dict[str, str] = {name: value for name, value in environment.items()
                                 if name.startswith(('CCACHE', 'LC_', 'LANG'))}
        self.assertEqual(found,
                         {'CCACHE_CONFIGPATH': str(work / 'ccache.conf'), 'CCACHE_RECACHE': '1', 'LC_ALL': 'C',
                          'CCACHE_STATSLOG': str(work / 'ccache-stats.log')})
        self.assertEqual(environment['CMAKE_CXX_COMPILER_LAUNCHER'], str(self.program))
        self.assertIn(f'cache_dir = {config.cache}/compiler-cache\n',
                      (work / 'ccache.conf').read_text(encoding='utf-8'))

    def test_what_a_build_compiled_is_counted_without_cmakes_probes(self) -> None:
        log: Path = self.root / 'stats.log'
        log.write_text(STATISTICS, encoding='utf-8')
        self.assertEqual(tapeout.count_compiles(log), {'compiled': 3, 'from_cache': 1})
        self.assertEqual(tapeout.compiles_text({'started': 1.0, 'finished': 61.0,
                                                'compiles': {'compiled': 3, 'from_cache': 1}}),
                         '60 s, 3 files compiled, 1 from the compiler cache')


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
        pins: tapeout.Pins = tapeout.pins_of(config)
        tapeout.place_sources(config, pins, work)
        self.assertEqual(tapeout.git(work / 'gui_forms', 'rev-parse', 'HEAD'), self.gui_forms)
        with mock.patch.dict(os.environ, {'CXXFLAGS': '-O0', 'GUI_FORMS_LLVM_RUNTIME': '/x'}):
            environment: dict[str, str] = tapeout.build_environment(config, pins, work, tapeout.CACHE_READ)
        self.assertNotIn('CXXFLAGS', environment)
        self.assertNotIn('GUI_FORMS_LLVM_RUNTIME', environment)
        name: str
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


class TrialApplicationTests(Workspace):
    def test_a_trial_is_marked_is_not_packaged_and_gives_way_to_a_real_build(self) -> None:
        root: Path = self.root / 'app'
        commit_files(root, {'gui_forms.lock': f'commit = "{self.gui_forms}"\n'})
        config: tapeout.Config = self.config('one')
        packaged: list[str] = []
        app: tapeout_app.App = tapeout_app.App('sample', root, ('sample',),
                                               package=lambda built: packaged.append('packager') or [['true']])
        folder: Path = self.root / 'build'
        arguments: Any = tapeout_app.parser_of(app)
        quiet: Any = mock.Mock(return_value='')
        with mock.patch.multiple(tapeout_app, run_logged=quiet, check_linked=quiet, toolchain_text=quiet,
                                 check_compiled=mock.Mock(return_value=1), binary_tools=quiet), \
                mock.patch.object(tapeout, 'load_config', return_value=config), \
                mock.patch.object(tapeout, 'config_path'), \
                mock.patch.object(tapeout, 'host_label', return_value='linux-x64'), mock.patch('builtins.print'):
            spec: tapeout.Spec = replace(self.spec(config), trial=True)
            tapeout.ensure(config, spec, QUICK, self.build)
            command: list[str] = ['--target', 'linux-x64', '--build', str(folder), '--output', str(self.root / 'dist')]
            with self.assertRaisesRegex(tapeout.TapeoutError, 'there is no sdk-linux-x64'):
                tapeout_app.build(app, arguments.parse_args(command))
            tapeout_app.build(app, arguments.parse_args([*command, '--trial']))
            self.assertEqual(packaged, [])
            self.assertTrue(json.loads((folder / tapeout_app.SDK_RECORD_NAME).read_text(encoding='utf-8'))['trial'])
            with self.assertRaisesRegex(macos_package.PackageError, 'never packaged or released'):
                macos_package.hand_over(folder / 'binary-tools/handover', self.root)
            # Even over the same real entry, a trial build's folder is emptied before a real one.
            tapeout.ensure(config, self.spec(config), QUICK, self.build)
            tapeout_app.build(app, arguments.parse_args([*command, '--trial']))
            self.assertTrue((folder / macos_package.TRIAL_NAME).is_file())
            tapeout_app.build(app, arguments.parse_args([*command, '--no-package']))
            self.assertFalse((folder / macos_package.TRIAL_NAME).exists())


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
