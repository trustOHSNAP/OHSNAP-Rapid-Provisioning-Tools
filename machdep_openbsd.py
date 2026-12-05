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


######################
# machdep_openbsd.py #
######################


from __future__ import annotations


# STANDARD LIBRARIES
import os
import shutil
import subprocess
import sys

#
# Try to avoid import recursion
#
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from machdep import Machdep


#
# CLASSES
#
class OpenBSD:
    
    #
    # Public API
    #
    def __init__(self: Machdep):
        pass
        

    def netboot_detach_command(self):
        return list()  # no setsid(1) in the OpenBSD base system; the script still makes the servers ignore TSTP


    def netboot_interface_setup(self, interface, ip, prefix):
        import ipaddress
        netmask = str(ipaddress.IPv4Network("0.0.0.0/%s" % prefix, strict=False).netmask)
        return {
            'add': ['ifconfig', interface, 'inet', ip, 'netmask', netmask, 'alias'],
            'up':  ['ifconfig', interface, 'up'],
            'del': ['ifconfig', interface, 'inet', ip, 'delete'],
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
            argv.insert(0, 'doas')

        if interactive:
            return run_command_interactive(argv)
        process = subprocess.Popen(argv, stdout=subprocess.PIPE, bufsize=1, universal_newlines=True)
        return drain_stdout_until_exit(process)


    #
    # Netboot helpers (used by autoinstall.py)
    #
    def netboot_dnsmasq_descriptor(self):
        # dnsmasq from the OpenBSD package of the same name, used in place.
        path = shutil.which('dnsmasq', path="/usr/local/sbin:/usr/local/bin:" + os.environ.get("PATH", ""))
        if path is None:
            from OortCommon import error
            error("dnsmasq is required for netboot but was not found. Install it with 'pkg_add dnsmasq'. OORT runs the binary itself, so the rc service need not be enabled and must not be running; 'Host operating systems' in the README says what else must not be running.")
        return { 'path': path, 'runInPlace': True }


    def netboot_http_server_command(self, settings):
        # OORT's own privilege-dropping stdlib server. OpenBSD's httpd(8) takes
        # none of the Apache flags, so we use ours here too.
        from OortCommon import configValue, CONFIG_KEY_EXECUTABLES_PATH
        import autoinstall as ai
        return [
            sys.executable,  # explicit interpreter: independent of the shebang and of doas's reset PATH
            os.path.join(configValue(CONFIG_KEY_EXECUTABLES_PATH), ai.OORT_HTTPD_FILENAME),
            "--bind", settings[ai.CONFIG_KEY_NETBOOT_HOST_IP],
            "--port", str(ai.NETBOOT_HTTP_PORT),
            "--directory", settings[ai.NETBOOT_FSROOT],
            "--user", settings[ai.NETBOOT_USER],
            "--access-log", settings[ai.NETBOOT_APACHE_ACCESS_FILE],
            "--error-log", settings[ai.NETBOOT_APACHE_ERROR_FILE],
            "--sentinel-file", settings[ai.NETBOOT_SENTINEL_FILE],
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
        # pf-based NAT on OpenBSD is not wired up yet; autoinstall degrades to a
        # clear message and leaves NAT to the operator on this host OS.
        raise NotImplementedError("automatic NAT is not implemented for OpenBSD hosts")
