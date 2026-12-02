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
import signal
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


    def run_command(self, cmd: list, superuser = False):
        exitCode = 0

        from OortCommon import debug

        debug("run_command(cmd = %r, superuser = %r)" % (cmd, superuser))

        if superuser:
            cmd.insert(0, 'sudo')

        try:
            with subprocess.Popen(cmd, stdout=subprocess.PIPE, bufsize=1, universal_newlines=True) as cmd:
                for line in cmd.stdout:
                    print(line, end='')
        except KeyboardInterrupt:
            cmd.send_signal(signal.SIGINT)
    
        return cmd.returncode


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
