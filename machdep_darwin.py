# ISC License
# 
# Copyright (c) 2022 OHSNAP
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


#####################
# machdep_darwin.py #
#####################


from __future__ import annotations


# STANDARD LIBRARIES
import os
import re
import subprocess

#
# Try to avoid import recursion
#
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from machdep import Machdep


#
# CLASSES
#
class Darwin:

    #
    # Public API
    #
    def __init__(self: Machdep):
        pass


    def netboot_detach_command(self):
        return list()  # no setsid(1) on macOS; the script still makes the servers ignore TSTP


    def netboot_interface_setup(self, interface, ip, prefix):
        import ipaddress
        netmask = str(ipaddress.IPv4Network("0.0.0.0/%s" % prefix, strict=False).netmask)
        return {
            'add': ['ifconfig', interface, 'inet', ip, 'netmask', netmask, 'alias'],
            'up':  ['ifconfig', interface, 'up'],
            'del': ['ifconfig', interface, 'inet', ip, '-alias'],
        }


    def netboot_interface_ipv4_addresses(self, interface):
        # The IPv4 addresses currently on the interface, read from 'ifconfig <iface>'.
        try:
            out = subprocess.run(['ifconfig', interface],
                                 capture_output=True, encoding='utf-8', check=True).stdout
        except Exception:
            return list()
        addresses = list()
        for line in out.splitlines():
            tokens = line.split()
            if tokens and tokens[0] == 'inet':
                addresses.append(tokens[1])
        return addresses


    def run_command(self, cmd: list, superuser = False, interactive = False):
        from OortCommon import debug
        from machdep import drain_stdout_until_exit, run_command_interactive

        debug("run_command(cmd = %r, superuser = %r, interactive = %r)" % (cmd, superuser, interactive))

        argv = list(cmd)
        if superuser:
            argv.insert(0, 'sudo')

        if interactive:
            return run_command_interactive(argv)
        process = subprocess.Popen(argv, stdout=subprocess.PIPE, bufsize=1, universal_newlines=True)
        return drain_stdout_until_exit(process)


    def mounted_removable_devices(self):
        import iokitBridge
        from iokitBridge import iokitGetMountedRemovableDevices
        return iokitGetMountedRemovableDevices()


    def unmount_disk(self, nodeName):
        unmountCommand = ['diskutil', 'unmountDisk', nodeName]
        self.run_command(unmountCommand)


    def erase_disk(self, nodeName):
        self.validate_disk_node(nodeName)
        print("Erasing %s..." % nodeName)
        eraseCommand = ['diskutil', 'eraseDisk', 'MS-DOS', 'OPENBSD', nodeName]
        self.run_command(eraseCommand)


    def validate_disk_node(self, nodeName):
        assert re.fullmatch(r'^disk[0-9]{1,2}$', nodeName) is not None, "nodeName '%s' is invalid!" % nodeName
        nodePath = os.path.join(r'/dev/', nodeName)
        assert os.path.exists(nodePath)
        assert not os.path.isdir(nodePath)
        assert not os.path.isfile(nodePath)


    #
    # Netboot helpers (used by autoinstall.py)
    #
    def netboot_dnsmasq_descriptor(self):
        # The dnsmasq binary the user has put under machdep/Darwin/, copied into the
        # runtime directory before use.
        from OortCommon import configValue, CONFIG_KEY_EXECUTABLES_PATH, MACHDEP_DIRNAME
        return {
            'path': os.path.join(configValue(CONFIG_KEY_EXECUTABLES_PATH), MACHDEP_DIRNAME, "Darwin", "dnsmasq", "dnsmasq"),
            'runInPlace': False,
        }


    def netboot_http_server_command(self, settings):
        # macOS's bundled Apache, configured by machdep/Darwin/apache.conf.
        import autoinstall as ai
        return [
            "httpd",
            "-X", # keep in foreground
            "-d", settings[ai.NETBOOT_RUNTIME],
            "-f", settings[ai.NETBOOT_APACHE_CONFIG_FILE],
            "-E", settings[ai.NETBOOT_APACHE_ERROR_FILE],
            "-c", "PidFile " + settings[ai.NETBOOT_APACHE_PID_FILE],
            "-c", "ErrorLog " + settings[ai.NETBOOT_APACHE_ERROR_FILE],
            "-c", "CustomLog " + settings[ai.NETBOOT_APACHE_ACCESS_FILE] + " stdlogformat",
            "-c", "ServerName " + settings[ai.CONFIG_KEY_NETBOOT_HOST_IP],
            "-c", "User " + settings[ai.NETBOOT_USER],
            "-c", "DocumentRoot " + settings[ai.NETBOOT_FSROOT],
        ]


    def netboot_uplink_interface(self):
        try:
            out = subprocess.run(['route', '-n', 'get', 'default'],
                                 capture_output=True, encoding='utf-8', check=True).stdout
        except Exception:
            return None
        for line in out.splitlines():
            if 'interface:' in line:
                return line.split(':', 1)[1].strip()
        return None

    def netboot_ip_forward_sysctl(self):
        return 'net.inet.ip.forwarding'

    def netboot_nat_commands(self, uplink, netbootInterface, subnet):
        # Our macOS HTTP path uses Apache, which has no install-complete signal
        # and pfctl NAT is not yet wired up
        raise NotImplementedError("automatic NAT is not yet implemented for macOS hosts")
