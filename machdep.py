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


##############
# machdep.py #
##############


#
# Try to avoid import recursion
#
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from machdep_darwin import Darwin
    from machdep_linux import Linux
    from machdep_openbsd import OpenBSD


#
# PUBLIC API
#

def machdepInit():
    machdep()

def machdep_run_command(cmd: list):
    return machdep().run_command(cmd)

def machdep_run_command_as_superuser(cmd: list, interactive: bool = False):
    return machdep().run_command(cmd, superuser=True, interactive=interactive)

def machdep_mounted_removable_devices():
    return machdep().mounted_removable_devices()

def machdep_unmount_disk(nodeName):
    return machdep().unmount_disk(nodeName)

def machdep_erase_disk(nodeName):
    return machdep().erase_disk(nodeName)

def machdep_validate_disk_node(nodeName):
    return machdep().validate_disk_node(nodeName)

# A dict with 'path' to the dnsmasq binary and 'runInPlace'. When runInPlace is
# False the caller copies the binary into the netboot runtime directory first.
def machdep_netboot_dnsmasq_descriptor():
    return machdep().netboot_dnsmasq_descriptor()

# The argv list that serves the netboot root over HTTP for the given autoinstall
# settings.
def machdep_netboot_http_server_command(settings: dict):
    return machdep().netboot_http_server_command(settings)

# An argv prefix that runs a netboot server in its own session (for example
# ['setsid', '--fork']), out of reach of the terminal's job control. It is [] on a host
# that has no such tool.
def machdep_netboot_detach_command():
    return machdep().netboot_detach_command()

# The host's internet-facing interface, i.e. the default-route device, or None
# when it cannot be determined.
def machdep_netboot_uplink_interface():
    return machdep().netboot_uplink_interface()

# The name of the sysctl that enables IPv4 forwarding on this host OS.
def machdep_netboot_ip_forward_sysctl():
    return machdep().netboot_ip_forward_sysctl()

# A dict of {'up', 'down'} argv lists that turn NAT for the netboot subnet on and
# off again.
def machdep_netboot_nat_commands(uplink, netbootInterface, subnet):
    return machdep().netboot_nat_commands(uplink, netbootInterface, subnet)

# The IPv4 addresses currently configured on the given interface. The list may be
# empty.
def machdep_netboot_interface_ipv4_addresses(interface: str):
    return machdep().netboot_interface_ipv4_addresses(interface)

# Commands that put the netboot host IP on the interface and later take it off
# again. Returns a dict of {'add', 'up', 'del'}, each an argv list. The caller
# runs 'add' only when the address is not on the interface yet, and 'del' only
# if its 'add' succeeded, so an address the user set up is left alone.
def machdep_netboot_interface_setup(interface: str, ip: str, prefix):
    return machdep().netboot_interface_setup(interface, ip, prefix)

def machdep_platform():
    return os.uname().sysname


# Print a child process's stdout as it arrives and return its exit code. We read
# stdout in a daemon thread and return as soon as the child itself exits, rather
# than waiting for stdout to reach end of file: a process the child left running
# in the background may still hold the pipe, and waiting for EOF here would then
# block for as long as that process runs, even though the child had already
# finished. A short join lets trailing output flush in the normal case, where
# the child closes the pipe as it exits. Ctrl-C is forwarded to the child.
def drain_stdout_until_exit(process):
    import threading

    def pump():
        try:
            for line in process.stdout:
                print(line, end='', flush=True)
        except (ValueError, OSError):
            pass  # stdout was closed from under us

    reader = threading.Thread(target=pump, daemon=True)
    reader.start()
    while True:
        try:
            process.wait()
            break
        except KeyboardInterrupt:
            process.send_signal(signal.SIGINT)
    reader.join(2)
    # Close our read end only once the reader has finished, i.e. the pipe is at
    # EOF (the normal case). If a grandchild still holds the write end, the
    # reader is blocked in a read that holds the buffer lock, and close() would
    # block on that lock until the pipe finally closed. In that case leave it;
    # the short-lived CLI frees the fd when it exits, and stopping a surviving
    # grandchild is the child's job.
    if not reader.is_alive():
        try:
            process.stdout.close()
        except (ValueError, OSError):
            pass
    return process.returncode


# Run a command that owns the terminal: stdin, stdout and stderr are the caller's
# own, not a pipe. The autoinstall netboot script needs this: it reads ENTER
# from the terminal and runs until then. Capturing its stdout in a pipe (as the
# non-interactive path does) would both keep the operator's ENTER from reaching it
# under sudo's pty and risk blocking on a server holding the pipe. Inheriting
# the terminal avoids both. Returns the command's exit code.
def run_command_interactive(argv):
    import subprocess
    process = subprocess.Popen(argv)  # inherit stdin/stdout/stderr
    while True:
        try:
            process.wait()
            break
        except KeyboardInterrupt:
            process.send_signal(signal.SIGINT)
    return process.returncode


#
# PRIVATE API
#

import os
import signal

from machdep_darwin import Darwin
from machdep_linux import Linux
from machdep_openbsd import OpenBSD

gMachdep = None

class Machdep(object):

    def run_command(self, cmd: list, superuser = False, interactive = False):
        raise NotImplementedError()

    def mounted_removable_devices(self):
        raise NotImplementedError()

    def unmount_disk(self, nodeName):
        raise NotImplementedError()

    def erase_disk(self, nodeName):
        raise NotImplementedError()

    def validate_disk_node(self, nodeName):
        raise NotImplementedError()

    def netboot_dnsmasq_descriptor(self):
        raise NotImplementedError()

    def netboot_http_server_command(self, settings):
        raise NotImplementedError()

    def netboot_interface_setup(self, interface, ip, prefix):
        raise NotImplementedError()

    def netboot_interface_ipv4_addresses(self, interface):
        raise NotImplementedError()

    def netboot_detach_command(self):
        raise NotImplementedError()

    def netboot_uplink_interface(self):
        raise NotImplementedError()

    def netboot_ip_forward_sysctl(self):
        raise NotImplementedError()

    def netboot_nat_commands(self, uplink, netbootInterface, subnet):
        raise NotImplementedError()

    
def GetMachindDependentClassName():
    osName = os.uname().sysname
    if osName == "Darwin":
        return Darwin
    elif osName == "OpenBSD":
        return OpenBSD
    elif osName == "Linux":
        return Linux
    else:
        from OortCommon import error # imported lazily: OortCommon imports this module
        error("The %s operating system is not currently supported as an OORT host (supported: macOS, OpenBSD, Linux)." % osName)


def machdep():
    global gMachdep
    if gMachdep is None:
        className = GetMachindDependentClassName()
        gMachdep = className()
    return gMachdep
