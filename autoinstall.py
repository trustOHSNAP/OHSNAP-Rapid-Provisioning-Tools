#!/usr/bin/env python3
# For Python 3.9.10 or later

# ISC License
# 
# Copyright (c) 2022-2026 OHSNAP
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


##################
# autoinstall.py #
##################

PROGRAM_DESCRIPTION = 'Run local BOOTP and HTTP servers to host netboot and/or set package downloads for automated installation on OpenBSD target system using autoinstall(8)'


# INTERNAL LIBRARIES
from OortArgs import OortArgs # must come first
from OortCommon import *
from machdep import *
from masterDisks import generateMasteringImageForHostname, prepareNetbootDirectories


# STANDARD LIBRARIES
import argparse
import asyncio
import glob
import ipaddress
import os
import pwd
import shlex
import shutil
import signal
import socket
import stat
import sys
import uuid


#
# CONSTANTS
#

INDEX_FILENAME =               "index.html"
BOOTP_LEASES_FILENAME =        "bootp.leases"
SPAWN_SCRIPT_FILENAME =        "runnetboot.sh"
OORT_HTTPD_FILENAME =          "oorthttpd.py"   # OORT's own netboot HTTP server, used where Apache is not (Linux, OpenBSD)

NETBOOT_HTTP_PORT =            80

NETBOOT_FSROOT =               "netboot-filesystem-root"
NETBOOT_RUNTIME =              "netboot-runtime-dir"
NETBOOT_USER =                 "netboot-unprivileged-user"
NETBOOT_LEASES_FILE =          "netboot-bootp-leases"
NETBOOT_APACHE_CONFIG_FILE =   "netboot-httpd-config"
NETBOOT_APACHE_PID_FILE =      "netboot-httpd-pid"
NETBOOT_APACHE_ERROR_FILE =    "netboot-httpd-errors"
NETBOOT_APACHE_ACCESS_FILE =   "netboot-httpd-log"
NETBOOT_DNSMASQ_EXEC_PATH =    "netboot-dnsmasq-executable"
NETBOOT_DNSMASQ_RUN_IN_PLACE = "netboot-dnsmasq-run-in-place"
NETBOOT_SENTINEL_FILE =        "netboot-sentinel-file"   # created when the target reports the install is done

DEFAULT_DOMAIN_NAME =          "unspecified.domain"
DEFAULT_NETBOOT_PREFIX =       24   # subnet prefix OORT puts on the netboot interface when config gives none


#
# CLASSES
#
class OpenBsdAutoInstaller:
    def __init__(self, hostdef):
        self.hostdef = hostdef
        self.s = dict() # settings for autoinstall process


    def runAutoinstallServer(self):
        self.s = self.getNetbootSettings()
        self.populateNetbootDirectory()
        self.spawnServerSubtasks()


    def getNetbootSettings(self):
        s = dict()

        configFilePath = configValue(CONFIG_KEY_CONFIGPATH)
        assert configFilePath is not None, "Configuration file path is missing from config"
        
        s[CONFIG_KEY_NETBOOT_INTERFACE] = configValue(CONFIG_KEY_NETBOOT_INTERFACE)
        assert s[CONFIG_KEY_NETBOOT_INTERFACE] is not None, "Configuration file %s is missing host network interface name for netboot (key: '%s')" % (configFilePath, CONFIG_KEY_NETBOOT_INTERFACE)
        assert any(s[CONFIG_KEY_NETBOOT_INTERFACE] in iface for iface in socket.if_nameindex()), "Network interface '%s' is not attached to the system. You may need to update your configuration file if the netboot interface has changed. (key: '%s')" % (s[CONFIG_KEY_NETBOOT_INTERFACE], CONFIG_KEY_NETBOOT_INTERFACE)  # make sure the specified network interface is found on the system

        s[CONFIG_KEY_NETBOOT_HOST_IP] = configValue(CONFIG_KEY_NETBOOT_HOST_IP)
        assert s[CONFIG_KEY_NETBOOT_HOST_IP] is not None and isIPv4(s[CONFIG_KEY_NETBOOT_HOST_IP]), "Configuration file %s has missing or invalid netboot host IP (key: '%s')" % (configFilePath, CONFIG_KEY_NETBOOT_HOST_IP)

        # Alert if the netboot interface does not already carry the configured host
        # IP. The generated runnetboot.sh assigns the address itself, so this
        # is not fatal, but an interface that already holds a different address is
        # usually the wrong one (or the host IP is stale) and would fail silently:
        # dnsmasq would serve a subnet the target can't reach so no lease gets assigned
        existingAddresses = machdep_netboot_interface_ipv4_addresses(s[CONFIG_KEY_NETBOOT_INTERFACE])
        if existingAddresses and s[CONFIG_KEY_NETBOOT_HOST_IP] not in existingAddresses:
            warn("netboot interface '%s' currently has %s, not the configured netboot host IP %s (key '%s'). OORT will add %s to it for this session; if that is unexpected, check that '%s' names the right interface and that '%s' is correct." % (
                s[CONFIG_KEY_NETBOOT_INTERFACE], ", ".join(existingAddresses), s[CONFIG_KEY_NETBOOT_HOST_IP],
                CONFIG_KEY_NETBOOT_HOST_IP, s[CONFIG_KEY_NETBOOT_HOST_IP], CONFIG_KEY_NETBOOT_INTERFACE, CONFIG_KEY_NETBOOT_HOST_IP))

        s[CONFIG_KEY_NETBOOT_TARGET_IP] = configValue(CONFIG_KEY_NETBOOT_TARGET_IP)
        assert s[CONFIG_KEY_NETBOOT_TARGET_IP] is not None and isIPv4(s[CONFIG_KEY_NETBOOT_TARGET_IP]), "Configuration file %s has missing or invalid netboot target IP (key: '%s')" % (configFilePath, CONFIG_KEY_NETBOOT_TARGET_IP)

        # The optional subnet prefix length must give a real subnet around the host
        # IP: a /0 would make the whole internet the netboot subnet, and NAT it.
        # It must also be written the way Python prints it (24 or 255.255.255.0):
        # the Linux backend hands the text to ip(8), which reads "024" as octal and
        # refuses a host mask such as 0.0.0.255, whereas Python takes both as /24.
        netbootPrefix = configValue(CONFIG_KEY_NETBOOT_PREFIX)
        if netbootPrefix is not None:
            try:
                netbootNetwork = ipaddress.ip_network("%s/%s" % (s[CONFIG_KEY_NETBOOT_HOST_IP], netbootPrefix), strict=False)
                netbootPrefixLength = netbootNetwork.prefixlen if "%s" % netbootPrefix in (str(netbootNetwork.prefixlen), str(netbootNetwork.netmask)) else 0
            except ValueError:
                netbootPrefixLength = 0
            assert netbootPrefixLength > 0, "Configuration file %s has invalid netboot subnet prefix '%s'; expected a prefix length from 1 to 32 or a netmask, such as 24 or 255.255.255.0 (key: '%s')" % (configFilePath, netbootPrefix, CONFIG_KEY_NETBOOT_PREFIX)

        s[CONFIG_KEY_NETBOOT_TARGET_MAC] = self.hostdef[HOSTMAP_FIELD_MACADDR]
        assert s[CONFIG_KEY_NETBOOT_TARGET_MAC] is not None and isMAC(s[CONFIG_KEY_NETBOOT_TARGET_MAC]), "Hostmap has missing or invalid netboot target MAC ('%s' = %r)" % (HOSTMAP_FIELD_MACADDR, s[CONFIG_KEY_NETBOOT_TARGET_MAC])
        
        s[HOSTOPTIONS_KEY_DOMAIN_NAME] = hostOptionsValue(self.hostdef[HOSTMAP_FIELD_HOSTNAME], HOSTOPTIONS_KEY_DOMAIN_NAME, DEFAULT_DOMAIN_NAME)
        assert s[HOSTOPTIONS_KEY_DOMAIN_NAME] is not None and isDomainName(s[HOSTOPTIONS_KEY_DOMAIN_NAME]), "Host %s domain name is malformed ('%s' = '%s')" % (self.hostdef[HOSTMAP_FIELD_HOSTNAME], HOSTOPTIONS_KEY_DOMAIN_NAME, s[HOSTOPTIONS_KEY_DOMAIN_NAME])
        
        # NETBOOT_FSROOT and NETBOOT_RUNTIME will be added later by .populateNetbootDirectory()

        return s
        

    def populateNetbootDirectory(self):
        hostdef = self.hostdef
        hostname = hostdef[HOSTMAP_FIELD_HOSTNAME]

        # Run the OpenBSD mastering script to download and stage the set packages
        diskManifests = generateMasteringImageForHostname(hostname)
        setsManifest = diskManifests['sets_disk']
        
        # Create the netboot directory structure
        netbootDirectories = prepareNetbootDirectories(hostdef, configValue(CONFIG_KEY_BUILD_ROOT_PATH))
        netbootHostDirectory = os.path.abspath(netbootDirectories['netboot_host'])
        
        # Update our settings
        self.s[NETBOOT_FSROOT] = os.path.abspath(netbootDirectories['netboot_root'])
        self.s[NETBOOT_RUNTIME] = os.path.abspath(netbootDirectories['netboot_runtime'])
        # The servers drop to the user whose uid runs this, whatever LOGNAME or USER say
        self.s[NETBOOT_USER] = pwd.getpwuid(os.getuid()).pw_name
        dnsmasqDescriptor = machdep_netboot_dnsmasq_descriptor()
        self.s[NETBOOT_DNSMASQ_EXEC_PATH] = dnsmasqDescriptor['path']
        self.s[NETBOOT_DNSMASQ_RUN_IN_PLACE] = dnsmasqDescriptor['runInPlace']
        self.s[NETBOOT_LEASES_FILE] = os.path.join(self.s[NETBOOT_RUNTIME], BOOTP_LEASES_FILENAME)
        self.s[NETBOOT_APACHE_CONFIG_FILE] = os.path.abspath(os.path.join(configValue(CONFIG_KEY_EXECUTABLES_PATH), MACHDEP_DIRNAME, machdep_platform(), NETBOOT_APACHE_CONFIG_FILENAME))
        self.s[NETBOOT_APACHE_PID_FILE] = os.path.join(self.s[NETBOOT_RUNTIME], NETBOOT_APACHE_PID_FILENAME)
        self.s[NETBOOT_APACHE_ERROR_FILE] = os.path.join(self.s[NETBOOT_RUNTIME], NETBOOT_APACHE_ERROR_LOG_FILENAME)
        self.s[NETBOOT_APACHE_ACCESS_FILE] = os.path.join(self.s[NETBOOT_RUNTIME], NETBOOT_APACHE_ACCESS_LOG_FILENAME)
        # Use a unique per-session sentinel file so that a leftover file from an earlier
        # install in this (reused) runtime directory can't be mistaken for this session's
        # completion signal, and clear any stale files while we're here.
        for staleSentinel in glob.glob(os.path.join(self.s[NETBOOT_RUNTIME], NETBOOT_SENTINEL_FILENAME % "*")):
            try:
                os.remove(staleSentinel)
            except OSError:
                pass
        self.s[NETBOOT_SENTINEL_FILE] = os.path.join(self.s[NETBOOT_RUNTIME], NETBOOT_SENTINEL_FILENAME % uuid.uuid4().hex)

        # Copy set packages from staging
        print("Copying set packages...")
        for setManifestEntry in setsManifest:
            src = setManifestEntry['abspath']
            dst = os.path.join(netbootHostDirectory, setManifestEntry['filename'])
            copyFileIfNeeded(src, dst)

        # Create an index.html file to identify the name of this host
        print("Writing %s..." % INDEX_FILENAME)
        indexFilePath = os.path.join(netbootHostDirectory, INDEX_FILENAME)
        with open(indexFilePath, 'w') as indexFile:
            indexFile.write(hostname)
    
        # Create empty Apache logs and bootp lease files as current user so that the sudo'd processes don't create them as root
        blankFilePaths = [
            self.s[NETBOOT_LEASES_FILE],
            self.s[NETBOOT_APACHE_ERROR_FILE],
            self.s[NETBOOT_APACHE_ACCESS_FILE]
        ]
        for fp in blankFilePaths:
            print("Writing %s..." % fp)
            with open(fp, 'w') as blankFile:
                blankFile.write('')


    def spawnServerSubtasks(self):
        dnsmasqPath = self.s[NETBOOT_DNSMASQ_EXEC_PATH]
        assert os.path.isfile(dnsmasqPath), "Missing Dnsmasq executable expected at %s" % dnsmasqPath

        hostname = self.hostdef[HOSTMAP_FIELD_HOSTNAME]

        # Build command invocations for BOOTP and HTTP servers
        if self.s[NETBOOT_DNSMASQ_RUN_IN_PLACE]:
            dnsmasqInvocation = dnsmasqPath
        else:
            dnsmasqInvocation = "./" + os.path.basename(dnsmasqPath) # copied into the runtime directory below
        bootpServerCmd = shlex.join([
            dnsmasqInvocation,
            "--keep-in-foreground",
            "--interface=" + self.s[CONFIG_KEY_NETBOOT_INTERFACE],
            "--bind-interfaces", # DNS and TFTP bind the addresses of that interface and of loopback (dnsmasq adds it), not the wildcard, so a resolver on another address does not conflict
            "--no-hosts",
            "--no-resolv",
            "--enable-tftp",
            "--tftp-root=" + self.s[NETBOOT_FSROOT],
            "--dhcp-leasefile=" + self.s[NETBOOT_LEASES_FILE],
            "--dhcp-range=" + self.s[CONFIG_KEY_NETBOOT_TARGET_IP] + ',' + self.s[CONFIG_KEY_NETBOOT_TARGET_IP],
            "--dhcp-host=" + self.s[CONFIG_KEY_NETBOOT_TARGET_MAC] + ',' + self.s[CONFIG_KEY_NETBOOT_TARGET_IP] + ',' + hostname + ',infinite',
            "--dhcp-boot=" + hostname + "/auto_install," + self.s[CONFIG_KEY_NETBOOT_HOST_IP],
            "--dhcp-option=option:domain-name," + self.s[HOSTOPTIONS_KEY_DOMAIN_NAME],
            "--user=" + self.s[NETBOOT_USER]
        ])
        
        httpServerArgv = machdep_netboot_http_server_command(self.s)
        httpServerCmd = shlex.join(httpServerArgv)
        # The install-complete handoff only works when the HTTP server we launch
        # writes the sentinel file as the target fetches the sentinel URL. macOS
        # serves the installer using Apache, which has no such endpoint, so there
        # the script just serves the installer until the user hits ENTER and
        # manually drives the on-screen text.
        sentinelActive = "--sentinel-file" in httpServerArgv

        # Post-install, serve DHCP and DNS only; drop TFTP/BOOTP, and remove
        # --no-resolv to allow forwarding DNS from the host's resolvers.
        dhcpDnsServerCmd = shlex.join([
            dnsmasqInvocation,
            "--keep-in-foreground",
            "--interface=" + self.s[CONFIG_KEY_NETBOOT_INTERFACE],
            "--bind-interfaces",
            "--no-hosts",
            "--dhcp-leasefile=" + self.s[NETBOOT_LEASES_FILE],
            "--dhcp-range=" + self.s[CONFIG_KEY_NETBOOT_TARGET_IP] + ',' + self.s[CONFIG_KEY_NETBOOT_TARGET_IP],
            "--dhcp-host=" + self.s[CONFIG_KEY_NETBOOT_TARGET_MAC] + ',' + self.s[CONFIG_KEY_NETBOOT_TARGET_IP] + ',' + hostname + ',infinite',
            "--dhcp-option=option:domain-name," + self.s[HOSTOPTIONS_KEY_DOMAIN_NAME],
            "--user=" + self.s[NETBOOT_USER]
        ])

        # Per-server log files, created now (unprivileged) so the root-run
        # servers append to them instead of owning freshly created root files.
        bootpLogPath = os.path.join(self.s[NETBOOT_RUNTIME], 'dnsmasq.log')
        httpLogPath = os.path.join(self.s[NETBOOT_RUNTIME], 'httpd.log')
        for logPath in (bootpLogPath, httpLogPath):
            if not os.path.exists(logPath):
                with open(logPath, 'w') as logFile:
                    logFile.write('')
        bootpPidPath = os.path.join(self.s[NETBOOT_RUNTIME], 'dnsmasq.pid')
        httpPidPath = os.path.join(self.s[NETBOOT_RUNTIME], 'httpd.pid')

        # Commands to put the netboot host IP on the interface and later remove
        # it, so OORT configures the netboot link itself instead of leaving the
        # user to run 'ip addr add' by hand before every session.
        netbootPrefix = configValue(CONFIG_KEY_NETBOOT_PREFIX)
        if netbootPrefix is None:
            netbootPrefix = DEFAULT_NETBOOT_PREFIX
        addrCommands = machdep_netboot_interface_setup(
            self.s[CONFIG_KEY_NETBOOT_INTERFACE], self.s[CONFIG_KEY_NETBOOT_HOST_IP], netbootPrefix)
        # If the interface already carries the host IP (the user set it up),
        # leave it be: skip the add, so the script never counts the address as its
        # own and takes it off again on the way out. This can't rely on 'add'
        # failing, because ifconfig on macOS and OpenBSD succeeds if an address
        # is added that's already there.
        assignNetbootAddr = shlex.join(addrCommands['add'])
        if self.s[CONFIG_KEY_NETBOOT_HOST_IP] in machdep_netboot_interface_ipv4_addresses(self.s[CONFIG_KEY_NETBOOT_INTERFACE]):
            assignNetbootAddr = "false"

        # NAT the netboot subnet out through the host's uplink once the install is
        # done. The uplink is the configured override or the host's default-route
        # interface; the subnet is the host IP's network. Where the host OS has no
        # NAT support (or no uplink), degrade to a clear on-screen note and leave
        # NAT to the user rather than guessing.
        netbootSubnet = str(ipaddress.ip_network(
            "%s/%s" % (self.s[CONFIG_KEY_NETBOOT_HOST_IP], netbootPrefix), strict=False))
        uplink = configValue(CONFIG_KEY_NETBOOT_UPLINK) or machdep_netboot_uplink_interface()
        natForwardKey = ""
        natUpBlock = natDownBlock = ":"
        natSupported = False
        natUnavailableReason = ""
        if uplink:
            try:
                natCmds = machdep_netboot_nat_commands(uplink, self.s[CONFIG_KEY_NETBOOT_INTERFACE], netbootSubnet)
                natForwardKey = machdep_netboot_ip_forward_sysctl()
                natUpBlock = "\n".join(shlex.join(c) + " || NAT_FAILED=1" for c in natCmds['up'])
                natDownBlock = "\n".join(shlex.join(c) + " 2> /dev/null || true" for c in natCmds['down'])
                natSupported = True
            except NotImplementedError:
                natUnavailableReason = "it is not implemented on this host yet"
        else:
            natUnavailableReason = "no uplink interface was found (set netboot-uplink-interface)"

        # Create a master spawning script to launch and later stop the servers
        varSubs = { "$NETBOOT_RUNTIME_DIR": os.path.abspath(self.s[NETBOOT_RUNTIME]),
                    "$BOOTP_SERVER_CMD": bootpServerCmd,
                    "$DHCPDNS_SERVER_CMD": dhcpDnsServerCmd,
                    "$HTTP_SERVER_CMD": httpServerCmd,
                    "$BOOTP_LOG": shlex.quote(bootpLogPath),
                    "$HTTP_LOG": shlex.quote(httpLogPath),
                    "$BOOTP_PIDFILE": shlex.quote(bootpPidPath),
                    "$HTTP_PIDFILE": shlex.quote(httpPidPath),
                    "$SENTINEL_FILE": shlex.quote(self.s[NETBOOT_SENTINEL_FILE]),
                    "$SENTINEL_ACTIVE_FLAG": "1" if sentinelActive else "",
                    "$NAT_SUPPORTED_FLAG": "1" if natSupported else "",
                    "$NAT_UNAVAILABLE_REASON": natUnavailableReason,
                    "$NETBOOT_INTERFACE": self.s[CONFIG_KEY_NETBOOT_INTERFACE],
                    "$NETBOOT_UPLINK": uplink or "(unknown)",
                    "$NAT_FORWARD_KEY": natForwardKey,
                    "$NAT_UP": natUpBlock,
                    "$NAT_DOWN": natDownBlock,
                    "$DETACH_SERVER": shlex.join(machdep_netboot_detach_command()),
                    "$ASSIGN_NETBOOT_ADDR": assignNetbootAddr,
                    "$NETBOOT_ADDR_UP": shlex.join(addrCommands['up']),
                    "$REMOVE_NETBOOT_ADDR": shlex.join(addrCommands['del'])}
        spawnScript = replaceVariablesInString(
'''#!/bin/sh
#
# This is an autogenerated script. It is a build product
# of the OHSNAP OpenBSD Rapid Provisioning Tools project.
# (https://github.com/trustOHSNAP)
#
# Any modifications made here will be overwritten when
# the autoinstall tool is run.
#

exitCode=1
DNSMASQ_PID=""
HTTPD_PID=""
READER_PID=""
WATCHER_PID=""
SENTINEL_PID=""
NETBOOT_ADDR_ADDED=""
NAT_ENABLED=""
NAT_FORWARD_OLD=""
NAT_FAILED=""
TRANSITIONED=""
USR2_HELD=""

# Capabilities of this host, determined at script generation time:
#
# SENTINEL_ACTIVE:
#   The HTTP installer server can be signalled that the target is done, so the
#   handoff below happens on its own.
# NAT_SUPPORTED:
#   OORT can NAT the netboot subnet out to the internet from this host (NAT is
#   implemented for its OS and an uplink was found). 
SENTINEL_ACTIVE="$SENTINEL_ACTIVE_FLAG"
NAT_SUPPORTED="$NAT_SUPPORTED_FLAG"

# Stop everything and leave nothing behind. The servers get TERM, then KILL
# after a short grace so one that ignores TERM can't wedge the shutdown; the
# helper subshells are killed and reaped. Signals are disarmed first so a late
# one can't kill this shell before the servers are down.
cleanup () {
    trap '' HUP QUIT INT TERM USR1 USR2
    trap - EXIT
    kill -KILL $READER_PID $WATCHER_PID $SENTINEL_PID 2> /dev/null
    # The servers are not our children (startServer runs in a subshell), so we
    # can't wait on them: TERM them, poll until gone, then KILL any that
    # ignored TERM.
    kill -TERM $DNSMASQ_PID $HTTPD_PID 2> /dev/null
    _i=0
    while [ $_i -lt 30 ]; do
        _alive=
        for _p in $DNSMASQ_PID $HTTPD_PID; do
            [ -n "$_p" ] && kill -0 "$_p" 2> /dev/null && _alive=1
        done
        [ -z "$_alive" ] && break
        sleep 0.1
        _i=$((_i + 1))
    done
    kill -KILL $DNSMASQ_PID $HTTPD_PID 2> /dev/null
    wait $READER_PID $WATCHER_PID $SENTINEL_PID 2> /dev/null
    # Undo NAT and restore IP forwarding to what it was, if we turned it on.
    if [ -n "$NAT_ENABLED" ]; then
        $NAT_DOWN
        [ -n "$NAT_FORWARD_KEY" ] && [ -n "$NAT_FORWARD_OLD" ] && sysctl -w "$NAT_FORWARD_KEY=$NAT_FORWARD_OLD" > /dev/null 2>&1
    fi
    # Take the netboot address back off if we were the ones who added it, so the
    # host's networking is left as we found it.
    [ -n "$NETBOOT_ADDR_ADDED" ] && $REMOVE_NETBOOT_ADDR > /dev/null 2>&1
    # Remove this session's sentinel file so it cannot linger and mislead a later run.
    rm -f $SENTINEL_FILE 2> /dev/null
    exit $exitCode
}

# A server exited on its own (the watcher below noticed). Say which one, put
# the end of its log on screen so the reason is visible, stop the other, exit 1.
serverDied () {
    trap '' USR1 USR2
    if ! kill -0 $DNSMASQ_PID 2> /dev/null; then
        echo "dnsmasq exited unexpectedly. Last lines of $BOOTP_LOG:"
        tail -n 5 $BOOTP_LOG 2> /dev/null | sed 's/^/    /'
    fi
    # httpd is stopped on purpose by the handoff, which empties HTTPD_PID
    if [ -n "$HTTPD_PID" ] && ! kill -0 $HTTPD_PID 2> /dev/null; then
        echo "httpd exited unexpectedly. Last lines of $HTTP_LOG:"
        tail -n 5 $HTTP_LOG 2> /dev/null | sed 's/^/    /'
    fi
    echo "Shutting down."
    exitCode=1
    cleanup
}

# USR2 means "something changed": either the target signaled that its install
# is complete (the sentinel file now exists), or a server exited. The first time
# the sentinel is seen we do the handoff and keep running; a server exit at any
# other time is a genuine failure.
onUsr2 () {
    if [ -e $SENTINEL_FILE ] && [ -z "$TRANSITIONED" ]; then
        transition
    else
        serverDied
    fi
}

# The target finished downloading (its install.site fetched the sentinel URL).
# Stop the HTTP installer server, restart dnsmasq as DHCP+DNS only (no TFTP or
# boot options), and, where NAT_SUPPORTED is set, turn on NAT so the target can
# reach the internet once it reboots. Then keep running, so DHCP and DNS (and
# NAT) stay up, until ENTER.
transition () {
    TRANSITIONED=1
    trap '' USR2            # a planned dnsmasq restart follows; do not treat it as a failure
    kill -KILL $WATCHER_PID $SENTINEL_PID 2> /dev/null
    WATCHER_PID=""
    SENTINEL_PID=""
    echo "Install complete: the target has downloaded install sets."
    if [ -n "$NAT_SUPPORTED" ]; then
        echo "Stopping the HTTP installer server and switching to DHCP, DNS and NAT..."
    else
        echo "Stopping the HTTP installer server and switching to DHCP and DNS..."
    fi
    kill -TERM $HTTPD_PID 2> /dev/null
    _i=0
    while [ $_i -lt 30 ] && kill -0 $HTTPD_PID 2> /dev/null; do sleep 0.1; _i=$((_i + 1)); done
    kill -KILL $HTTPD_PID 2> /dev/null
    HTTPD_PID=""
    kill -TERM $DNSMASQ_PID 2> /dev/null
    _i=0
    while [ $_i -lt 30 ] && kill -0 $DNSMASQ_PID 2> /dev/null; do sleep 0.1; _i=$((_i + 1)); done
    kill -KILL $DNSMASQ_PID 2> /dev/null
    DNSMASQ_PID=$(startServer $BOOTP_PIDFILE $BOOTP_LOG $DHCPDNS_SERVER_CMD)
    if [ -n "$NAT_FORWARD_KEY" ]; then
        NAT_FORWARD_OLD=$(sysctl -n "$NAT_FORWARD_KEY" 2> /dev/null)
    fi
    # NAT counts as ours from before its first change, so that cleanup undoes it
    # even if we're stopped halfway through bringing it up. The down commands
    # ignore errors, so undoing a step that was never taken doesn't stop the rest.
    NAT_ENABLED=1
    if [ -n "$NAT_FORWARD_KEY" ]; then
        # Forwarding is turned on only if its old value could be read to put back
        [ -n "$NAT_FORWARD_OLD" ] && sysctl -w "$NAT_FORWARD_KEY=1" > /dev/null 2>&1 || NAT_FAILED=1
    fi
    $NAT_UP
    if [ -n "$NAT_FAILED" ]; then
        # Take back whatever part of it did come up
        $NAT_DOWN
        [ -n "$NAT_FORWARD_KEY" ] && [ -n "$NAT_FORWARD_OLD" ] && sysctl -w "$NAT_FORWARD_KEY=$NAT_FORWARD_OLD" > /dev/null 2>&1
        NAT_ENABLED=""
        echo "dnsmasq still serves DHCP and DNS on $NETBOOT_INTERFACE, but NAT via $NETBOOT_UPLINK"
        echo "could not be set up and is not available. Configure IP forwarding and NAT by hand"
        echo "for the target to reach the internet after it reboots."
    elif [ -n "$NAT_SUPPORTED" ]; then
        echo "NAT is up via $NETBOOT_UPLINK; dnsmasq still serves DHCP and DNS on $NETBOOT_INTERFACE."
        echo "The target can reach the internet after it reboots."
    else
        echo "dnsmasq still serves DHCP and DNS on $NETBOOT_INTERFACE, but automatic NAT is"
        echo "not set up on this host. Configure IP forwarding and NAT by hand for the target"
        echo "to reach the internet after it reboots."
    fi
    echo "Press [ENTER] when you're finished to shut the netboot server down."
    # Keep watching the new dnsmasq so a later crash is still noticed. The trap
    # goes back first, so that even a crash right after the restart counts.
    trap "onUsr2" USR2
    ( while kill -0 $DNSMASQ_PID 2> /dev/null; do sleep 1; done; kill -USR2 $$ ) < /dev/null > /dev/null 2>&1 3<&- &
    WATCHER_PID="$!"
}

# Start a server and report its pid. Its stdin is /dev/null and all its output
# is appended to its log. On a Linux host with setsid it is started through
# 'setsid --fork', so it runs in its own session with no controlling terminal
# and no terminal signal (stop or hangup) can reach it; elsewhere it stays in
# this script's session. A wrapper records its pid on every host, since with
# --fork this shell cannot see it: $$ is the wrapper shell, which exec turns
# into the server, so the recorded pid is the server's own. Ctrl-C and
# Ctrl-\\ are ignored here (the server ignores them already), and so are HUP
# and TERM, except while the server is launched: for that moment a trap that
# does nothing catches them instead, because an ignored signal stays ignored
# in the server while a caught one is back at its default there. So the pid is
# always reported; the calling shell's trap for the signal runs only after
# that, and so can stop the server.
startServer () {
    trap '' INT QUIT
    trap '' HUP TERM
    _pf="$1"; _log="$2"; shift 2
    rm -f "$_pf"
    trap ':' HUP TERM
    $DETACH_SERVER sh -c 'echo $$ > "$1"; shift; exec "$@"' oort-server "$_pf" "$@" < /dev/null >> "$_log" 2>&1 3<&- &
    trap '' HUP TERM
    _i=0
    while [ ! -s "$_pf" ] && [ $_i -lt 50 ]; do sleep 0.1; _i=$((_i + 1)); done
    cat "$_pf" 2> /dev/null
}

cd "$NETBOOT_RUNTIME_DIR"

exec 3<&0   # keep our stdin for the key reader below; async jobs otherwise get /dev/null

trap "cleanup" HUP QUIT TERM EXIT
trap "exitCode=0; cleanup" INT
trap 'echo "Cleaning up..."; exitCode=0; cleanup' USR1
trap "onUsr2" USR2

# Neither Ctrl-Z nor sudo's job-control relay may suspend this controller or
# its servers: in the field the servers were found stopped ('T' in ps), alive
# but frozen, with empty logs and nothing listening. An ignored signal is
# inherited across exec, so this also covers every server and helper started
# below; on a Linux host with setsid the servers are additionally moved into
# their own session, out of this process group entirely.
trap '' TSTP

# Put the netboot host IP on the interface ourselves unless it's already there:
# dnsmasq needs it so the DHCP range is in scope (otherwise "no address range
# available") and the HTTP server binds it. An address that was already there
# when this script was generated is left alone (the add is then 'false'), and
# whatever we add we remove again in cleanup.
if $ASSIGN_NETBOOT_ADDR > /dev/null 2>&1; then
    NETBOOT_ADDR_ADDED=1
    $NETBOOT_ADDR_UP > /dev/null 2>&1
    echo "Assigned the netboot address to $NETBOOT_INTERFACE for this session."
fi

# Each server is started by startServer: in its own session on a Linux host with
# setsid, stdin /dev/null, output to its log. Such a server has no descriptor
# open on this script's terminal. If a server misbehaves, its log file beside
# this script has the details.
echo "Starting BOOTP server..."
DNSMASQ_PID=$(startServer $BOOTP_PIDFILE $BOOTP_LOG $BOOTP_SERVER_CMD)
echo "dnsmasq started (pid $DNSMASQ_PID); logging to $BOOTP_LOG"

echo "Starting HTTP server..."
HTTPD_PID=$(startServer $HTTP_PIDFILE $HTTP_LOG $HTTP_SERVER_CMD)
echo "httpd started (pid $HTTPD_PID); logging to $HTTP_LOG"

echo
echo "The autoinstall server is now running. To install OpenBSD on the target:"
echo
echo "    1. Connect the target to this machine with an Ethernet cable."
echo "    2. Boot the target into the OpenBSD installer."
echo "    3. If the installation doesn't begin on its own, choose the"
echo "       '(A) autoinstall' option in the installer."
if [ -n "$SENTINEL_ACTIVE" ]; then
    # The target can tell us when it has finished downloading, so the handoff is
    # automatic. Where NAT_SUPPORTED is set we also try to bring up NAT;
    # otherwise, or if that fails, the user does it.
    if [ -n "$NAT_SUPPORTED" ]; then
        echo
        echo "Automated installation in progress. Do not stop this server"
        echo "until all post-install tasks have completed."
        echo
        echo "Press [ENTER] at any time to shut the netboot server down."
    else
        echo
        echo "When the target finishes downloading, this host will provide DHCP and DNS"
        echo "but not NAT service: $NAT_UNAVAILABLE_REASON."
        echo "To give the target internet access after it reboots, set up IP forwarding"
        echo "and NAT by hand."
        echo
        echo "Press [ENTER] after post-install tasks have finished."
    fi
else
    # No completion signal on this host (the installer is served by Apache, which
    # has no sentinel endpoint), so nothing happens on its own: watch the target and
    # stop the server yourself once it has installed and rebooted.
    echo "    4. Wait until the file sets has finished downloading and have started to install."
    echo
    echo "Press [ENTER] once OpenBSD has finished installing and the target has rebooted."
    echo "(Exiting early may interrupt an installation in progress.)"
fi

# Wait for whichever comes first: ENTER, Ctrl-C, the target signalling that its
# install is done, or a server exiting. POSIX read(1) has no timeout ('read -t'
# is a bash/ksh extension that dash, the /bin/sh of Debian and Ubuntu, rejects)
# and POSIX sh has no wait-for-any, so a tiny reader subshell turns ENTER into
# USR1, a watcher turns a server's exit into USR2, and a third watcher turns the
# appearance of the sentinel file (written by oorthttpd when the target fetches
# the install-complete URL) into USR2 as well. This shell blocks in wait, which
# POSIX guarantees returns as soon as a trapped signal arrives. Of the helpers,
# only the reader touches the terminal, to read ENTER; their output goes to
# /dev/null. A USR2 that comes while the helpers are being started (a server
# that died at once, or a sentinel file already there) is held back and acted on
# only once all their PIDs are recorded, so cleanup and the handoff can always
# stop every one of them. The sentinel-file watcher also stops by itself once this
# shell is gone, and then signals nothing.
trap "USR2_HELD=1" USR2
( read dummy <&3; kill -USR1 $$ ) > /dev/null 2>&1 &
READER_PID="$!"
( while kill -0 $DNSMASQ_PID 2> /dev/null && kill -0 $HTTPD_PID 2> /dev/null; do sleep 1; done; kill -USR2 $$ ) < /dev/null > /dev/null 2>&1 3<&- &
WATCHER_PID="$!"
( while kill -0 $$ 2> /dev/null; do if [ -e $SENTINEL_FILE ]; then kill -USR2 $$; break; fi; sleep 1; done ) < /dev/null > /dev/null 2>&1 3<&- &
SENTINEL_PID="$!"
trap "onUsr2" USR2
[ -n "$USR2_HELD" ] && onUsr2

# Block until a trap fires. transition() returns here and we wait again; ENTER,
# Ctrl-C and an unexpected server exit all run cleanup, which exits.
while :; do wait; done

''', varSubs)

        userRXMode = stat.S_IRUSR | stat.S_IXUSR
        
        spawnScriptPath = os.path.join(self.s[NETBOOT_RUNTIME], SPAWN_SCRIPT_FILENAME)
        # delete existing file since we can't overwrite it due to previously unset write permission
        if os.path.exists(spawnScriptPath):
            os.remove(spawnScriptPath)
        with open(spawnScriptPath, 'w') as spawnScriptFile:
            spawnScriptFile.write(spawnScript)
        os.chmod(spawnScriptPath, userRXMode)
        
        # Copy a bundled dnsmasq binary to the local netboot runtime directory so that we can chroot() there
        if not self.s[NETBOOT_DNSMASQ_RUN_IN_PLACE]:
            src = dnsmasqPath
            dst = os.path.join(self.s[NETBOOT_RUNTIME], os.path.basename(dnsmasqPath))
            copyFileIfNeeded(src, dst)
            os.chmod(dst, userRXMode)
        
        # Re-read the script file we just wrote out just out of sheer paranoia
        with open(spawnScriptPath, 'r') as reopenedSpawnScriptFile:
            reopenedSpawnScript = reopenedSpawnScriptFile.read()
        assert reopenedSpawnScript == spawnScript, "Server master spawning script has been altered. Privilege escalation aborted."
        
        shouldSpawn = False
        print("\n\n*********************************************************************************************")
        print("*********************************************************************************************")
        print("*********************************************************************************************")
        print(reopenedSpawnScript)
        print("*********************************************************************************************")
        print("*********************************************************************************************")
        print("*********************************************************************************************")
        userInput = input("\n\n--> WARNING: You are about to run the above script with ROOT PRIVILEGES. Are you sure you want to do this? Type 'root' [ENTER] to continue or any other key to abort:  ")
        if userInput == "root":
            shouldSpawn = True
        else:
            print("Aborting.")
            exit()
        
        if shouldSpawn:
            print("Spinning up background tasks...")
            machdep_run_command_as_superuser([ spawnScriptPath ], interactive=True)


def main(argv):
    global PROGRAM_DESCRIPTION
    argParser = OortArgs(PROGRAM_DESCRIPTION)
    argParser.addArg("hostname", help="Name of host to be provisioned")
    args = OortInit(argParser)

    hostname = args.hostname

    # Load host definition
    hostdef = getHostDefinition(hostname)
    if hostdef is None:
        error("No host found with name '%s'" % hostname)

    # Print host configuration
    printHostConfigurationForDefinition(hostdef)
    
    print("Initiating autoinstall server setup...")
    ai = OpenBsdAutoInstaller(hostdef)
    ai.runAutoinstallServer()


if __name__ == "__main__":
    main(sys.argv[1:])
