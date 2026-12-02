#!/usr/bin/env python3
# For Python 3.9.10 or later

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


################
# oorthttpd.py #
################

PROGRAM_DESCRIPTION = 'Minimal static HTTP server that vends the netboot tree with least privilege and no dependencies'

# Minimal static HTTP server that vends OORT's netboot tree on Linux and
# OpenBSD. The autoinstall server script starts it as root in order to bind
# port 80, binds the listening socket, then drops to the unprivileged user
# named with --user prior to serving any requests, exactly the way dnsmasq's
# own --user does. It serves the netboot root read-only using only the Python
# standard library.
#
#     oorthttpd.py --bind 10.99.0.1 --port 80 --directory /path/to/netroot \
#                  --user oort [--access-log FILE] [--error-log FILE]


# STANDARD LIBRARIES
import argparse
import grp
import http.server
import os
import pwd
import sys


#
# CONSTANTS
#
# Control characters, which a client can put in its request line, go into the
# logs escaped as \xNN so that they cannot act on the terminal of whoever reads
# them. A backslash is doubled so that a request for the literal text \x1b does
# not log like one carrying a real ESC.
LOG_CONTROL_CHARACTER_ESCAPES = str.maketrans({c: "\\x%02x" % c for c in list(range(0x20)) + list(range(0x7f, 0xa0))})
LOG_CONTROL_CHARACTER_ESCAPES[ord("\\")] = "\\\\"


#
# CLASSES
#
# Serves static GET and HEAD only, and writes its access and error logs to the
# files chosen on the command line. Anything that would write to the served
# tree over HTTP is rejected.
class NetbootHandler(http.server.SimpleHTTPRequestHandler):
    server_version = "oorthttpd/1.0"
    accessLog = sys.stdout
    errorLog = sys.stderr

    # Access and error lines go to the files picked on the command line (stdout
    # and stderr by default), one line per event and flushed as it is written.
    def log_message(self, format, *args):
        self.accessLog.write("%s - - [%s] %s\n" % (self.address_string(), self.log_date_time_string(), (format % args).translate(LOG_CONTROL_CHARACTER_ESCAPES)))
        self.accessLog.flush()

    def log_error(self, format, *args):
        self.errorLog.write("%s - - [%s] %s\n" % (self.address_string(), self.log_date_time_string(), (format % args).translate(LOG_CONTROL_CHARACTER_ESCAPES)))
        self.errorLog.flush()

    def do_POST(self):
        self.send_error(405, "Method Not Allowed")

    do_PUT = do_DELETE = do_PATCH = do_POST


# Switch to an unprivileged user and stay there for good. It is a no-op when we
# are already running as that user, since there is nothing to drop.
def dropPrivileges(username):
    entry = pwd.getpwnam(username)
    if os.getuid() == entry.pw_uid and os.getgid() == entry.pw_gid:
        return
    if os.getuid() != 0:
        raise SystemExit("oorthttpd: must be started as root to switch to user '%s'" % username)
    groups = [g.gr_gid for g in grp.getgrall() if username in g.gr_mem] + [entry.pw_gid]
    os.setgroups(sorted(set(groups)))
    os.setgid(entry.pw_gid)
    os.setuid(entry.pw_uid)
    if os.getuid() != entry.pw_uid:
        raise SystemExit("oorthttpd: failed to drop privileges to '%s'" % username)
    os.environ["HOME"] = entry.pw_dir


def serve(bindAddress, port, directory, username, accessLogPath=None, errorLogPath=None):
    directory = os.path.abspath(directory)
    if not os.path.isdir(directory):
        raise SystemExit("oorthttpd: %s is not a directory" % directory)

    class Handler(NetbootHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=directory, **kwargs)

    # Bind while still privileged, then drop privileges before serving anything
    server = http.server.ThreadingHTTPServer((bindAddress, port), Handler, bind_and_activate=False)
    server.allow_reuse_address = True
    server.server_bind()
    server.server_activate()
    dropPrivileges(username)
    # Never serve as root: told to drop to root itself, or to another account
    # with uid 0, dropPrivileges leaves us root
    if os.getuid() == 0 or os.geteuid() == 0:
        server.server_close()
        raise SystemExit("oorthttpd: refusing to serve as root; --user must name an unprivileged user, not '%s'" % username)

    if accessLogPath:
        Handler.accessLog = open(accessLogPath, "a")
    if errorLogPath:
        Handler.errorLog = open(errorLogPath, "a")

    print("oorthttpd: serving %s on http://%s:%i/ as user %s" % (directory, server.server_address[0], server.server_address[1], username), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def main(argv):
    parser = argparse.ArgumentParser(description="Static HTTP server for OORT netboot that drops privileges after binding")
    parser.add_argument("--bind", required=True, help="IP address to listen on (the netboot host IP)")
    parser.add_argument("--port", type=int, default=80)
    parser.add_argument("--directory", required=True, help="netboot filesystem root to serve")
    parser.add_argument("--user", required=True, help="unprivileged user to serve as")
    parser.add_argument("--access-log", help="file to append access log lines to (default: stdout)")
    parser.add_argument("--error-log", help="file to append error log lines to (default: stderr)")
    args = parser.parse_args(argv)
    serve(args.bind, args.port, args.directory, args.user, args.access_log, args.error_log)


if __name__ == "__main__":
    main(sys.argv[1:])
