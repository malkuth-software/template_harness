"""Unit tests for freebsd_sysroot.py: every FreeBSD cross build links against exactly the base the lock pins.

Properties (archives are built in a temporary directory; nothing touches the network or the M4):
  F1  the shipped lock pins both FreeBSD machines to release 15.2 from STXlib's appliance artefacts on
      the M4, with triples that name the release;
  F2  a table missing any field, with an extra field, or with any field of the wrong type or form is
      refused, naming the table;
  F3  an archive whose size or digest differs from the pin is refused and leaves no sysroot behind;
  F4  whatever an archive holds, unpacking writes nothing outside the sysroot and nothing outside the
      members: absolute paths, ".." parts and links that leave the sysroot are skipped or refused;
      the base's absolute links become relative links that resolve inside it;
  F5  a sysroot whose stamp names the pin is reused; any other stamp is unpacked again.
"""
from __future__ import annotations

import copy
import hashlib
import io
import os
from pathlib import Path
import sys
import tarfile
import tempfile
import tomllib
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import freebsd_sysroot  # noqa: E402

LOCK = Path(__file__).resolve().parent / 'toolchain.lock'
REQUIRED = ('usr/lib/crt1.o', 'usr/lib/libc++.so', 'usr/lib/libcxxrt.so', 'usr/include/sys/param.h')


def shipped_tables() -> dict[str, dict[str, object]]:
    return tomllib.loads(LOCK.read_text(encoding='utf-8'))['freebsd_sysroot']


def build_archive(path: Path, extra: list[tarfile.TarInfo] | None = None,
                  links: dict[str, str] | None = None) -> None:
    with tarfile.open(path, 'w:gz') as tar:
        for name in REQUIRED + ('lib/libc.so.7', 'usr/share/man/man1/ls.1', 'boot/kernel/kernel'):
            data = name.encode()
            info = tarfile.TarInfo('./' + name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        for name, target in (links or {}).items():
            info = tarfile.TarInfo('./' + name)
            info.type = tarfile.SYMTYPE
            info.linkname = target
            tar.addfile(info)
        for info in extra or []:
            tar.addfile(info, io.BytesIO(b'x' * info.size) if info.isfile() else None)


def pin_for(arch: str, archive: Path) -> freebsd_sysroot.Pin:
    table = copy.deepcopy(shipped_tables()[arch])
    data = archive.read_bytes()
    table['sha256'] = hashlib.sha256(data).hexdigest()
    table['bytes'] = len(data)
    return freebsd_sysroot.parse_pin(arch, table)


class ShippedLock(unittest.TestCase):  # F1
    def test_tables(self) -> None:
        for arch in freebsd_sysroot.ARCHES:
            pin = freebsd_sysroot.load_pin(LOCK, arch)
            self.assertEqual(pin.release, '15.2')
            self.assertTrue(pin.triple.endswith('-unknown-freebsd15.2'))
            self.assertTrue(pin.source.startswith('m4mini:/Volumes/Storage/stxlib_workers/appliance/'))
            self.assertEqual(set(pin.members), set(freebsd_sysroot.ALLOWED_MEMBERS))


class MalformedTables(unittest.TestCase):  # F2
    BAD = {
        'release': [15.2, '15', 'x.y', ''],
        'build': ['15.3-BETA1', '', 7],
        'triple': ['aarch64-unknown-freebsd15', 'x86_64-unknown-linux-gnu', ''],
        'source': ['/no/host', 'm4mini:relative', 'm4mini:/a/../b', ''],
        'asset': ['other.tar.gz', 'base.zip', ''],
        'sha256': ['A' * 64, '0' * 63, 'g' * 64, ''],
        'bytes': [0, -1, '1', True, 1.5],
        'members': [[], ['etc'], ['lib', 'lib'], 'lib', ['usr']],
    }

    def test_every_field(self) -> None:
        for arch in freebsd_sysroot.ARCHES:
            good = shipped_tables()[arch]
            freebsd_sysroot.parse_pin(arch, good)
            for field in good:
                missing = {key: value for key, value in good.items() if key != field}
                with self.assertRaisesRegex(freebsd_sysroot.PinError, f'freebsd_sysroot."{arch}"'):
                    freebsd_sysroot.parse_pin(arch, missing)
                for value in self.BAD[field]:
                    changed = dict(good)
                    changed[field] = value
                    with self.assertRaisesRegex(freebsd_sysroot.PinError, f'freebsd_sysroot."{arch}"',
                                                msg=f'{field}={value!r}'):
                        freebsd_sysroot.parse_pin(arch, changed)
            extra = dict(good)
            extra['url'] = 'https://example.invalid/'
            with self.assertRaises(freebsd_sysroot.PinError):
                freebsd_sysroot.parse_pin(arch, extra)
        with self.assertRaises(freebsd_sysroot.PinError):
            freebsd_sysroot.parse_pin('arm64', None)


class Verification(unittest.TestCase):  # F3
    def test_size_and_digest(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            archive = Path(scratch) / '15.2-BETA1-aarch64-dyn.tar.gz'
            build_archive(archive)
            good = pin_for('arm64', archive)
            sysroot = Path(scratch) / 'targets' / 'freebsd-arm64' / 'sysroot'
            for changed in (freebsd_sysroot.Pin(**{**good.__dict__, 'bytes': good.bytes + 1}),
                            freebsd_sysroot.Pin(**{**good.__dict__, 'sha256': '0' * 64})):
                with self.assertRaises(freebsd_sysroot.PinError):
                    freebsd_sysroot.unpack(changed, archive, sysroot)
                self.assertFalse(sysroot.exists())
                self.assertEqual(list(sysroot.parent.glob('.staging.*')), [])


class Containment(unittest.TestCase):  # F4
    def hostile_entries(self) -> list[tarfile.TarInfo]:
        entries = []
        for name in ('/etc/passwd', '../escape', 'usr/lib/../../escape', 'usr/lib/../../../escape2'):
            info = tarfile.TarInfo(name)
            info.size = 1
            entries.append(info)
        return entries

    def test_nothing_leaves(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            base = Path(scratch)
            archive = base / '15.2-BETA1-aarch64-dyn.tar.gz'
            build_archive(archive, extra=self.hostile_entries(),
                          links={'usr/lib/libc++.so.1': '/lib/libc.so.7', 'usr/lib/relative.so': '../../lib/libc.so.7'})
            pin = pin_for('arm64', archive)
            sysroot = base / 'targets' / 'freebsd-arm64' / 'sysroot'
            freebsd_sysroot.unpack(pin, archive, sysroot)
            for path in base.rglob('*'):
                if path == archive or path.name.startswith('15.2'):
                    continue
                self.assertTrue(str(path).startswith(str(sysroot)) or path in sysroot.parents, path)
            for path in sysroot.rglob('*'):
                relative = path.relative_to(sysroot).as_posix()
                if relative == freebsd_sysroot.STAMP:
                    continue
                self.assertTrue(any(relative == m or relative.startswith(m + '/') or m.startswith(relative + '/')
                                    for m in pin.members), relative)
                if path.is_symlink():
                    resolved = path.resolve()
                    self.assertTrue(str(resolved).startswith(str(sysroot.resolve())), (relative, resolved))
            self.assertFalse((sysroot / 'boot').exists())
            self.assertTrue((sysroot / 'usr/lib/libc++.so.1').resolve().samefile(sysroot / 'lib/libc.so.7'))

    def test_escaping_link_refused(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            base = Path(scratch)
            archive = base / '15.2-BETA1-aarch64-dyn.tar.gz'
            build_archive(archive, links={'usr/lib/out.so': '../../../outside'})
            pin = pin_for('arm64', archive)
            sysroot = base / 'targets' / 'freebsd-arm64' / 'sysroot'
            with self.assertRaises(freebsd_sysroot.PinError):
                freebsd_sysroot.unpack(pin, archive, sysroot)
            self.assertFalse(sysroot.exists())

    def test_member_rule(self) -> None:
        members = freebsd_sysroot.ALLOWED_MEMBERS
        for name in ('/lib/x', '../lib/x', 'lib/../etc/x', '', '.', 'usr', 'usr/libexec/x', 'libx/y'):
            self.assertFalse(freebsd_sysroot.member_kept(name, members), name)
        for name in ('lib', './lib/x', 'usr/lib/libc.so', 'usr/include/c++/v1/__config'):
            self.assertTrue(freebsd_sysroot.member_kept(name, members), name)


class Stamp(unittest.TestCase):  # F5
    def test_reuse(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            archive = Path(scratch) / '15.2-BETA1-aarch64-dyn.tar.gz'
            build_archive(archive)
            pin = pin_for('arm64', archive)
            sysroot = Path(scratch) / 'targets' / 'freebsd-arm64' / 'sysroot'
            freebsd_sysroot.unpack(pin, archive, sysroot)
            self.assertTrue(freebsd_sysroot.stamped(pin, sysroot))
            other = freebsd_sysroot.Pin(**{**pin.__dict__, 'sha256': 'f' * 64})
            self.assertFalse(freebsd_sysroot.stamped(other, sysroot))
            (sysroot / freebsd_sysroot.STAMP).write_text('changed\n', encoding='utf-8')
            self.assertFalse(freebsd_sysroot.stamped(pin, sysroot))


if __name__ == '__main__':
    unittest.main()
