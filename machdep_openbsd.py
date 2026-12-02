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
class OpenBSD:
    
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
            cmd.insert(0, 'doas')

        try:
            with subprocess.Popen(cmd, stdout=subprocess.PIPE, bufsize=1, universal_newlines=True) as cmd:
                for line in cmd.stdout:
                    print(line, end='')
        except KeyboardInterrupt:
            cmd.send_signal(signal.SIGINT)
    
        return cmd.returncode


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
            os.path.join(configValue(CONFIG_KEY_EXECUTABLES_PATH), ai.OORT_HTTPD_FILENAME),
            "--bind", settings[ai.CONFIG_KEY_NETBOOT_HOST_IP],
            "--port", str(ai.NETBOOT_HTTP_PORT),
            "--directory", settings[ai.NETBOOT_FSROOT],
            "--user", settings[ai.NETBOOT_USER],
            "--access-log", settings[ai.NETBOOT_APACHE_ACCESS_FILE],
            "--error-log", settings[ai.NETBOOT_APACHE_ERROR_FILE],
        ]
