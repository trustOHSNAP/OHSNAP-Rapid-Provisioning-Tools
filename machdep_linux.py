# ISC License
#
# Copyright (c) 2026 OHSNAP
#
# Permission to use, copy, modify, and/or distribute this software for any
# purpose with or without fee is hereby granted, provided that the above
# copyright notice and this permission notice appear in all copies.
#
# THE SOFTWARE IS PROVIDED "AS IS" AND THE AUTHOR DISCLAIMS ALL WARRANTIES WITH
# REGARD TO THIS SOFTWARE INCLUDING ALL IMPLIED WARRANTIES OF MERCHANTABILITY
# AND FITNESS. IN NO EVENT SHALL THE AUTHOR BE LIABLE FOR ANY SPECIAL, DIRECT,
# INDIRECT, OR CONSEQUENTIAL DAMAGES OR ANY DAMAGES WHATSOEVER RESULTING FROM
# LOSS OF USE, DATA OR PROFITS, WHETHER IN AN ACTION OF CONTRACT, NEGLIGENCE OR
# OTHER TORTIOUS ACTION, ARISING OUT OF OR IN CONNECTION WITH THE USE OR
# PERFORMANCE OF THIS SOFTWARE.


####################
# machdep_linux.py #
####################

# Linux host support. Relies only on util-linux (lsblk, findmnt, wipefs,
# umount, blockdev), sudo, and a system dnsmasq package for netboot.


from __future__ import annotations


# STANDARD LIBRARIES
import json
import os
import re
import shutil
import signal
import stat
import subprocess

#
# Try to avoid import recursion
#
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from machdep import Machdep


#
# CONSTANTS
#
DISK_NODE_PATTERN = r'^(sd[a-z]+|mmcblk[0-9]+|nvme[0-9]+n[0-9]+|vd[a-z]+)$'

# Where removable media are mounted. A disk with anything on it mounted
# elsewhere, used as swap or belonging to a ZFS pool counts as in use by the host
REMOVABLE_MEDIA_MOUNT_ROOTS = ('/media', '/run/media', '/mnt')

# dnsmasq is normally installed outside a regular user's PATH
SBIN_SEARCH_PATH = "/usr/local/sbin:/usr/sbin:/sbin:" + os.environ.get("PATH", "")


#
# CLASSES
#
class Linux:

    #
    # Public API
    #
    def __init__(self: Machdep):
        pass


    def run_command(self, cmd: list, superuser = False):
        from OortCommon import debug

        debug("run_command(cmd = %r, superuser = %r)" % (cmd, superuser))

        argv = list(cmd)
        if superuser:
            argv.insert(0, 'sudo')

        with subprocess.Popen(argv, stdout=subprocess.PIPE, bufsize=1, universal_newlines=True) as process:
            try:
                for line in process.stdout:
                    print(line, end='')
            except KeyboardInterrupt:
                process.send_signal(signal.SIGINT)

        return process.returncode


    def mounted_removable_devices(self):
        # Removable or hot-plugged disks, whether or not they are mounted.
        # Unlike macOS, a Linux host rarely auto-mounts an SD card or USB stick
        # that was just inserted, so "mounted" is not a useful filter here. A disk
        # is left out, even if it is marked removable, when anything on it counts
        # as in use by the host: swap, a ZFS pool member (imported or not), or a
        # mount point outside /media, /run/media and /mnt, which the kernel's mount
        # table is searched for by device number, device name and btrfs file system UUID.
        devices = list()
        for disk in self._lsblk_disks():
            if disk['type'] != 'disk':
                continue
            if not (self._flag(disk, 'rm') or self._flag(disk, 'hotplug')):
                continue
            if self._is_system_disk(disk):
                continue
            label = " ".join(part.strip() for part in [disk.get('vendor'), disk.get('model')] if part and part.strip()) # lsblk pads these fields
            if not label:
                label = disk['name']
            if disk.get('tran'):
                label += " (%s)" % disk['tran']
            devices.append({
                'name': label.strip(),
                'node': disk['name'],
                'size': int(disk['size'] or 0),
            })
        return devices


    def unmount_disk(self, nodeName):
        # Unmount every mount point of the disk and of everything on it
        # (partitions, LUKS, LVM), innermost first, and stop unless afterwards
        # nothing on the disk is mounted any more.
        from OortCommon import error
        self.validate_disk_node(nodeName)
        nodePath = os.path.join('/dev', nodeName)
        for disk in self._lsblk_disks(nodePath):
            for mountpoint in sorted(self._mountpoints(disk), reverse=True):
                print("Unmounting %s..." % mountpoint)
                exitCode = self.run_command(['umount', mountpoint], superuser=True)
                if exitCode != 0:
                    error("Cannot unmount '%s' from %s: umount exited with code %i" % (mountpoint, nodePath, exitCode))
        for disk in self._lsblk_disks(nodePath):
            mountpoints = self._mountpoints(disk)
            if len(mountpoints) > 0:
                error("%s is still mounted after unmounting (%s); refusing to go on" % (nodePath, ", ".join(mountpoints)))


    def erase_disk(self, nodeName):
        # Remove all filesystem and partition-table signatures from the disk.
        from OortCommon import error
        self.validate_disk_node(nodeName)
        self.unmount_disk(nodeName)
        print("Erasing /dev/%s..." % nodeName)
        exitCode = self.run_command(['wipefs', '--all', '--force', '/dev/' + nodeName], superuser=True)
        if exitCode != 0:
            error("Cannot erase /dev/%s: wipefs exited with code %i" % (nodeName, exitCode))
        # The exit status is ignored: where udev runs, it re-reads the partition
        # table itself when wipefs closes the disk, so this may fail with EBUSY while
        # it does, and a stale partition table does not matter to the dd that follows.
        self.run_command(['blockdev', '--rereadpt', '/dev/' + nodeName], superuser=True)


    def validate_disk_node(self, nodeName):
        assert re.fullmatch(DISK_NODE_PATTERN, nodeName) is not None, "nodeName '%s' is invalid! Expected a whole-disk name such as sdb or mmcblk0" % nodeName
        nodePath = os.path.join('/dev', nodeName)
        assert os.path.exists(nodePath), "%s does not exist" % nodePath
        try:
            mode = os.stat(nodePath).st_mode
        except OSError as e:
            raise AssertionError("%s cannot be examined: %s" % (nodePath, e))
        assert stat.S_ISBLK(mode), "%s is not a block device" % nodePath
        for disk in self._lsblk_disks(nodePath):
            points = self._system_mountpoints(disk)
            assert len(points) == 0, "Refusing to modify %s: it is in use by this host (%s)%s" % (nodePath, ", ".join(points), "; a ZFS pool member counts as in use, also of a pool that is not imported, until its label is cleared" if "[ZFS]" in points else "")


    #
    # Netboot helpers (used by autoinstall.py)
    #
    def netboot_dnsmasq_descriptor(self):
        # Location of dnsmasq; we use the system binary in place.
        path = shutil.which('dnsmasq', path=SBIN_SEARCH_PATH)
        if path is None:
            from OortCommon import error
            error("dnsmasq is required for netboot but was not found. Install your distribution's dnsmasq package (e.g. 'apt install dnsmasq' or 'dnf install dnsmasq'). OORT runs the binary itself, so stop the system dnsmasq service if installing the package started it (Debian's and Ubuntu's packages enable it); 'Host operating systems' in the README says what else must not be running.")
        return { 'path': path, 'runInPlace': True }


    def netboot_http_server_command(self, settings):
        # Argv for the netboot HTTP server: OORT's own privilege-dropping stdlib server.
        from OortCommon import configValue, CONFIG_KEY_EXECUTABLES_PATH
        import autoinstall as ai
        return [
            os.path.join(configValue(CONFIG_KEY_EXECUTABLES_PATH), ai.OORT_HTTPD_FILENAME),
            "--bind", settings[ai.CONFIG_KEY_NETBOOT_HOST_IP],
            "--port", str(ai.NETBOOT_HTTP_PORT),
            "--directory", settings[ai.NETBOOT_FSROOT],
            "--user", settings[ai.NETBOOT_USER],
            "--access-log", settings[ai.NETBOOT_APACHE_ACCESS_FILE],
            "--error-log", settings[ai.NETBOOT_APACHE_ERROR_FILE],
        ]


    #
    # Private helpers (all lsblk access goes through _lsblk())
    #
    def _lsblk(self, args):
        # Run lsblk and return its parsed JSON output.
        result = subprocess.run(['lsblk', '--json', '--bytes'] + args, capture_output=True, encoding='utf-8', check=True)
        return json.loads(result.stdout)


    def _lsblk_disks(self, nodePath=None):
        args = ['--output', 'NAME,KNAME,MAJ:MIN,SIZE,RM,HOTPLUG,TYPE,TRAN,VENDOR,MODEL,MOUNTPOINT,FSTYPE,UUID']
        if nodePath is not None:
            args.append(nodePath)
        return self._lsblk(args).get('blockdevices', list())


    @staticmethod
    def _flag(entry, key):
        # lsblk emits true/false in newer versions and "1"/"0" strings in older ones
        value = entry.get(key)
        return value in (True, 1, "1", "true")


    def _findmnt(self):
        # The kernel's mount table: every mount, with its device in SOURCE (without
        # the [/subvolume] suffix of a btrfs or bind mount), in MAJ:MIN and in UUID
        result = subprocess.run(['findmnt', '--json', '--list', '--nofsroot', '--output', 'SOURCE,TARGET,MAJ:MIN,UUID'], capture_output=True, encoding='utf-8', check=True)
        return json.loads(result.stdout).get('filesystems', list())


    @staticmethod
    def _is_mounted_from(entry, mount):
        # A btrfs mount has an anonymous MAJ:MIN, and a root file system mounted
        # without an initramfs has /dev/root as its SOURCE, so either may match.
        # The SOURCE of a multi-device btrfs names one member only, so the others
        # match by file system UUID; that of a multi-device bcachefs names every
        # member, separated by ":"
        if mount.get('maj:min') == entry['maj:min']:
            return True
        if entry.get('fstype') == 'btrfs' and entry.get('uuid') and mount.get('uuid') == entry['uuid']:
            return True
        devicePaths = (os.path.realpath('/dev/' + entry['kname']), os.path.realpath('/dev/mapper/' + entry['name']))
        return any(source.startswith('/dev/') and os.path.realpath(source) in devicePaths for source in (mount.get('source') or '').split(':'))


    def _mountpoints(self, disk):
        # Return every mountpoint of the disk and everything on it (partitions, LUKS,
        # LVM), "[SWAP]" for active swap and "[ZFS]" for a ZFS pool member, whose
        # file systems the mount table names by pool, not by device. lsblk's
        # MOUNTPOINT names only one mount point per device, so the others come
        # from the kernel's mount table
        mounts = self._findmnt()
        points = list()
        def walk(entry):
            if entry.get('mountpoint') and entry['mountpoint'] not in points:
                points.append(entry['mountpoint'])
            if entry.get('fstype') == 'zfs_member' and "[ZFS]" not in points:
                points.append("[ZFS]")
            for mount in mounts:
                if self._is_mounted_from(entry, mount) and mount['target'] not in points:
                    points.append(mount['target'])
            for child in entry.get('children') or list():
                walk(child)
        walk(disk)
        return points


    def _system_mountpoints(self, disk):
        # What counts as use of the disk by the host itself: swap, a ZFS pool member
        # (imported or not), and every mount point outside the places where
        # removable media are mounted
        return [p for p in self._mountpoints(disk) if not any(p == root or p.startswith(root + '/') for root in REMOVABLE_MEDIA_MOUNT_ROOTS)]


    def _is_system_disk(self, disk):
        return len(self._system_mountpoints(disk)) > 0
