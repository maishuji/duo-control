"""Boot a disposable VM and run the keeper scenarios on a virtual evdev touchpad.

Usage: python3 -B tests/draw_evdev_vm.py QEMU_ROOT [services]

With "services", the guest boots the host's systemd and runs the guardian and
keeper as separate units. Nothing is installed on the host.

QEMU_ROOT is an unpacked QEMU tree with its libraries and firmware. The VM has
no disk, network, display or host input. Root is not needed. It uses the running
kernel's image and modules and deletes everything it builds.
"""
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import sysconfig
import tempfile

REPO = Path(__file__).resolve().parents[1]
RELEASE = os.uname().release
MODULES = Path('/lib/modules', RELEASE, 'kernel/drivers/input')
SYSTEMD = Path('/usr/lib/systemd/systemd')
INIT = '''#!/usr/bin/busybox sh
export PATH=/usr/bin
busybox mount -t proc proc /proc
busybox mount -t sysfs sys /sys
busybox mount -t devtmpfs dev /dev
busybox mount -t tmpfs tmp /tmp
busybox insmod /evdev.ko
busybox insmod /uinput.ko
'''
RUN_TESTS = '''cd /repo
PYTHONPATH=tests:. python3 -B tests/draw_evdev_guest.py 2>&1
busybox poweroff -f
'''
RUN_SYSTEMD = 'exec %s --log-level=warning --log-target=console\n' % SYSTEMD


def copy(root, source):
    target = root / str(source).lstrip('/')
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(source, target)


def libraries(*binaries):
    found = set()
    for binary in binaries:
        output = subprocess.run(['ldd', binary], capture_output=True, text=True, check=True).stdout
        found.update(re.findall(r'(/\S+) \(0x', output))
    return found


def build(root, services):
    for name in ('usr/bin', 'usr/lib', 'usr/lib64', 'proc', 'sys', 'dev', 'tmp'):
        (root / name).mkdir(parents=True)
    for name in ('lib', 'lib64', 'bin'):
        (root / name).symlink_to('usr/' + name)
    python = Path(sys.executable).resolve()
    stdlib = Path(sysconfig.get_path('stdlib'))
    shutil.copytree(stdlib, root / str(stdlib).lstrip('/'), ignore=shutil.ignore_patterns(
        '__pycache__', 'test', 'idlelib', 'ensurepip', 'lib2to3', 'config-*', 'dist-packages', 'site-packages'))
    shutil.copy('/usr/bin/busybox', root / 'usr/bin/busybox')
    shutil.copy(python, root / 'usr/bin/python3')
    for library in libraries('/usr/bin/busybox', python, *stdlib.glob('lib-dynload/*.so')):
        copy(root, library)
    shutil.copy(MODULES / 'evdev.ko', root)
    shutil.copy(MODULES / 'misc/uinput.ko', root)
    for name in ('integrations', 'tests'):
        for source in (REPO / name).rglob('*.py'):
            target = root / 'repo' / source.relative_to(REPO)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(source, target)
    if services:
        sys.path[:0] = [str(REPO), str(REPO / 'tests')]
        from draw_services_guest import install
        install(root)
        for program in (SYSTEMD, Path('/usr/bin/systemctl')):
            copy(root, program)
            for library in libraries(program):
                copy(root, library)
    (root / 'init').write_text(INIT + (RUN_SYSTEMD if services else RUN_TESTS))
    (root / 'init').chmod(0o755)


def main(qemu, services=False):
    with tempfile.TemporaryDirectory(prefix='duo-evdev-') as scratch:
        root, image = Path(scratch, 'root'), Path(scratch, 'initramfs')
        root.mkdir()
        build(root, services)
        names = b'\0'.join(str(p.relative_to(root)).encode() for p in sorted(root.rglob('*')))
        with image.open('wb') as output:
            subprocess.run(['cpio', '--null', '--create', '--format=newc', '--quiet', '--owner=0:0'],
                           input=names, stdout=output, cwd=root, check=True)
        sandbox = ['bwrap', '--unshare-all', '--die-with-parent', '--new-session', '--cap-drop', 'ALL',
                   '--ro-bind', str(Path(qemu).resolve()), '/', '--tmpfs', '/dev', '--tmpfs', '/run', '--tmpfs', '/tmp',
                   '--dev-bind', '/dev/null', '/dev/null', '--dev-bind', '/dev/urandom', '/dev/urandom',
                   '--dev-bind', '/dev/kvm', '/dev/kvm', '--proc', '/proc',
                   '--ro-bind', '/boot/vmlinuz-' + RELEASE, '/run/kernel', '--ro-bind', str(image), '/run/initramfs',
                   '--clearenv', '--setenv', 'LD_LIBRARY_PATH', '/usr/lib/x86_64-linux-gnu']
        vm = ['/usr/bin/qemu-system-x86_64', '-no-user-config', '-nodefaults', '-no-reboot',
              '-machine', 'pc,accel=kvm', '-cpu', 'host', '-smp', '2', '-m', '1024',
              '-display', 'none', '-nic', 'none', '-monitor', 'none', '-serial', 'stdio',
              '-bios', '/usr/share/seabios/bios-256k.bin', '-L', '/usr/share/qemu',
              '-kernel', '/run/kernel', '-initrd', '/run/initramfs',
              '-append', 'console=ttyS0 quiet panic=-1 rdinit=/init duo_draw_evdev_guest=1',
              '-sandbox', 'on,obsolete=deny,elevateprivileges=deny,spawn=deny,resourcecontrol=deny']
        try:
            result = subprocess.run(sandbox + vm, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, timeout=300)
        except subprocess.TimeoutExpired as error:
            print((error.stdout or b'').decode(errors='replace'))
            print('The VM did not finish in time.')
            return 1
    log = result.stdout.decode(errors='replace')
    print(log)
    return 0 if result.returncode == 0 and 'DUO-EVDEV-RESULT PASS' in log else 1


if __name__ == '__main__':
    if len(sys.argv) not in (2, 3) or sys.argv[2:] not in ([], ['services']):
        sys.exit(__doc__)
    sys.exit(main(sys.argv[1], services=len(sys.argv) == 3))
