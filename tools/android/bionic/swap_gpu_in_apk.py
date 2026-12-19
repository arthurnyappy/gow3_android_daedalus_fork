#!/usr/bin/env python3
"""Swap the renderer (libgow3gpu.so) inside an official Daedalus Bionic APK.

Only the Snapdragon runtime (assets/runtime.payload) changes: its libgow3gpu.so is replaced
and assets/runtime.sha256 is rewritten, so the launcher reinstalls the runtime on first start.
Everything else (CPU/AOT, drivers, Mali runtime, launcher) stays byte-identical. The output is
unsigned and unaligned: run zipalign and apksigner on it.

Same method as stage_ubo_runtime.py: the new renderer must still export every symbol that the
other native components of the payload import from the old one.
"""
import argparse
import hashlib
import io
import subprocess
import tarfile
import tempfile
import zipfile
from pathlib import Path

GPU = 'gow3port/arm64/lib/libgow3gpu.so'
CONSUMERS = ('gow3port/arm64/bin/gow3-probe', 'gow3port/arm64/lib/libgow3cpu.so',
             'gow3port/arm64/lib/libgow3present.so', 'gow3port/arm64/lib/libc++_shared.so')
PAYLOAD = 'assets/runtime.payload'
DIGEST = 'assets/runtime.sha256'


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def symbols(llvm_nm, elf, *mode):
    table = subprocess.check_output([str(llvm_nm), '-D', '--format=posix', *mode, str(elf)],
                                    text=True)
    return {line.split()[0] for line in table.splitlines() if line.strip()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('base_apk', type=Path)
    parser.add_argument('gpu', type=Path, help='the new libgow3gpu.so')
    parser.add_argument('llvm_bin', type=Path, help='NDK llvm bin directory')
    parser.add_argument('out_apk', type=Path)
    args = parser.parse_args()

    with zipfile.ZipFile(args.base_apk) as apk, tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        payload = apk.read(PAYLOAD)
        if sha256(payload) != apk.read(DIGEST).decode().strip():
            raise SystemExit('Base APK: runtime.payload does not match runtime.sha256')

        new_gpu = work / 'libgow3gpu.so'
        new_gpu.write_bytes(args.gpu.read_bytes())
        subprocess.run([str(args.llvm_bin / 'llvm-strip'), '--strip-unneeded', str(new_gpu)],
                       check=True)
        nm = args.llvm_bin / 'llvm-nm'

        with tarfile.open(fileobj=io.BytesIO(payload), mode='r:gz') as source:
            old_gpu = work / 'libgow3gpu-original.so'
            old_gpu.write_bytes(source.extractfile(GPU).read())
            imports = set()
            for name in CONSUMERS:
                try:
                    member = source.extractfile(name)
                except KeyError:
                    continue
                consumer = work / Path(name).name
                consumer.write_bytes(member.read())
                imports |= symbols(nm, consumer, '--undefined-only')
            missing = ((imports & symbols(nm, old_gpu, '--defined-only'))
                       - symbols(nm, new_gpu, '--defined-only'))
            if missing:
                raise SystemExit(f'New renderer lacks symbols the runtime uses: {sorted(missing)}')

            new_payload = io.BytesIO()
            replaced = False
            with tarfile.open(fileobj=new_payload, mode='w:gz', compresslevel=6) as target:
                for member in source:
                    if member.name == GPU:
                        data = new_gpu.read_bytes()
                        member.size = len(data)
                        target.addfile(member, io.BytesIO(data))
                        replaced = True
                    else:
                        target.addfile(member,
                                       source.extractfile(member) if member.isfile() else None)
            if not replaced:
                raise SystemExit(f'Base APK payload has no {GPU}')
        payload_bytes = new_payload.getvalue()
        digest = sha256(payload_bytes)

        args.out_apk.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(args.out_apk, 'w') as out:
            for info in apk.infolist():
                name = info.filename
                # The old signature cannot stay: apksigner signs the new APK.
                if name.startswith('META-INF/') and (
                        name.endswith(('.SF', '.RSA', '.DSA', '.EC')) or name == 'META-INF/MANIFEST.MF'):
                    continue
                if name == PAYLOAD:
                    data = payload_bytes
                elif name == DIGEST:
                    data = (digest + '\n').encode()
                else:
                    data = apk.read(info)
                copy = zipfile.ZipInfo(name, date_time=info.date_time)
                copy.compress_type = info.compress_type  # keep stored entries stored
                copy.external_attr = info.external_attr
                out.writestr(copy, data)

    print(f'Renderer replaced; new runtime payload: {digest}')
    print(f'Unsigned APK: {args.out_apk}')


if __name__ == '__main__':
    main()
