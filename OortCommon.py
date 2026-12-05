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


# Domain name validation code used in isDomainName() is derived from python-validators (https://github.com/python-validators/validators):
#
# python-validators License:
#
# The MIT License (MIT)
# 
# Copyright (c) 2013-2014 Konsta Vesterinen
# 
# Permission is hereby granted, free of charge, to any person obtaining a copy of
# this software and associated documentation files (the "Software"), to deal in
# the Software without restriction, including without limitation the rights to
# use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of
# the Software, and to permit persons to whom the Software is furnished to do so,
# subject to the following conditions:
# 
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
# 
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS
# FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR
# COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER
# IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN
# CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.


#################
# OortCommon.py #
#################


# INTERNAL LIBRARIES
from OortArgs import OortArgs # must come first
import machdep
from machdep import machdepInit


# STANDARD LIBRARIES
import csv
import hashlib
import http.client
from ipaddress import ip_address, IPv4Address
import json
import os
import platform
import re
import shutil
import socket
import string
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request


#
# CONSTANTS
#
CSV_COMMENT_START =          "#"
JSON_FILE_EXTENSION =        "json"
JSON_COMMENT_KEY =           "__COMMENT_FILENAME__"

### Configuration
CONFIG_FILE_BASE_NAME =      "CONFIG"
CONFIG_FILE_EXTENSION =      JSON_FILE_EXTENSION

CONFIG_DIR_ENV_VAR_NAME =   "OORTCONFIGDIR"
CONFIG_DIR_ALIAS_FILENAME = ".oortconfigpath"
CONFIG_DIR_DOT_DIRNAME =    ".oortconfig"

# Hardcoded config keys
CONFIG_KEY_CONFIGPATH =         "config-file-path"
CONFIG_KEY_EXECUTABLES_PATH =   "exec-dir"

# User-settable config keys
CONFIG_KEY_BUILD_ROOT_PATH =    "build-dir"
CONFIG_KEY_NETBOOT_INTERFACE =  "netboot-interface"
CONFIG_KEY_NETBOOT_HOST_IP =    "netboot-host-ip"
CONFIG_KEY_NETBOOT_TARGET_IP =  "netboot-target-ip"
CONFIG_KEY_NETBOOT_TARGET_MAC = "netboot-target-mac"
CONFIG_KEY_NETBOOT_PREFIX =     "netboot-prefix"   # subnet prefix length OORT assigns to the netboot interface (default 24)
CONFIG_KEY_NETBOOT_UPLINK =     "netboot-uplink-interface"   # host's internet-facing interface for post-install NAT (default: auto-detect)

### Domains
DOMAIN_COMMON =              "common"
DOMAIN_REALM =               "realm"
DOMAIN_ROLE =                "role"
DOMAIN_BOARD =               "board"
DOMAIN_HOST =                "host"
# Override hierarchy (last one wins):  common -> realm -> role -> board -> host
DOMAINS = [DOMAIN_COMMON, DOMAIN_REALM, DOMAIN_ROLE, DOMAIN_BOARD, DOMAIN_HOST]

### Hostmap file
HOSTMAP_FILENAME =           "HOSTMAP.csv"
HOSTMAP_FIELD_HOSTNAME =     "HOSTNAME"
HOSTMAP_FIELD_REALM =        "REALM"
HOSTMAP_FIELD_ROLE =         "ROLE"
HOSTMAP_FIELD_OSFLAVOR =     "OSFLAVOR"
HOSTMAP_FIELD_BOARD =        "BOARD"
HOSTMAP_FIELD_ADMIN_IP =     "ADMIN_IP"
HOSTMAP_FIELD_MACADDR =      "MAC"
HOSTMAP_FIELD_OPTIONS_DICT = "options"

HOST_ROLE_VIRTUAL =          "VIRTUAL"

OSFLAVOR_STABLE =            "stable"
OSFLAVOR_CURRENT =           "current"

OPENBSD_CURRENT_DIRNAME =    "snapshots"
OPENBSD_PACKAGES_DIRNAME =   "packages"

#### Boardmap file
BOARDMAP_FILENAME =          "BOARDMAP.csv"
BOARDMAP_FIELD_BOARDNAME =   "BOARDNAME"
BOARDMAP_FIELD_SYSARCH =     "SYSARCH"
BOARDMAP_FIELD_PKGARCH =     "PKGARCH"
BOARDMAP_FIELD_BOOTLOADER_BOARDNAME = "BOOTLOADER_BOARD_NAME"
BOARDMAP_FIELD_BOOT_DEVICES = "INSTALL_BOOT_DEVICES"
BOARDMAP_FIELD_IMAGE_INFIX = "INSTALL_IMAGE_NAME_INFIX"
BOARDMAP_FIELD_FLASH_OPTIONS = "flashOptions" # not stored in BOARDMAP.csv; see _FLASHOPTIONS.json


#### Host options file
HOSTOPTIONS_KEY_DOMAIN_NAME = "domain-name"
HOSTOPTIONS_KEY_INSTALLURL  = "etc-install-url"


FLASHOPTIONS_FILENAME =      "_FLASHOPTIONS.json"
BOOTLOADER_FILENAME =        "_BOOTLOADER.json"
HOSTOPTIONS_FILENAME =       "_OPTIONS.json"

MACHDEP_DIRNAME =            "machdep"

NETBOOT_APACHE_CONFIG_FILENAME = "apache.conf"
NETBOOT_APACHE_PID_FILENAME = "apache.pid"
NETBOOT_APACHE_ACCESS_LOG_FILENAME = "apache_access.log"
NETBOOT_APACHE_ERROR_LOG_FILENAME = "apache_error.log"
NETBOOT_SENTINEL_FILENAME =    "install-complete-%s.sentinel"  # %s: a per-session token, so a leftover sentinel from an earlier install is never mistaken for this session's

SHA256_READ_CHUNK_SIZE =     1024 * 1024 # read a file in chunks of 1MB when computing SHA256 hash

# OpenBSD version detection. MIRROR_ROOT_HTTP_URL is the single
# source of truth for the mirror (masterDisks reads it from here too). The
# homepage is OpenBSD's own statement of the current -release, and the
# signing-key name in a snapshot directory's SHA256.sig is the version of the
# snapshots in it. The announced release is cross-checked against amd64,
# which every release publishes.
MIRROR_ROOT_HTTP_URL =       'https://cdn.openbsd.org/pub/OpenBSD/'
OPENBSD_HOMEPAGE_URL =       'https://www.openbsd.org/'
OPENBSD_DETECTION_ARCH =     'amd64'
OPENBSD_SHA256_SIG_FILENAME = 'SHA256.sig'
# DEPRECATED: RELEASE.txt is no longer read: each host's OSFLAVOR sets its
# OpenBSD version. A runtime warning is generated to remind the user to delete this.
OPENBSD_VERSION_FILENAME =   "RELEASE.txt"


#
# GLOBAL VARIABLES
#
# Persistent
gConfig = dict()
gVerboseLogs = False # set from the -v/--verbosity argument in OortInit()
gCsvCache = dict()
gBoardmap = None
gHostMap = None
gOpenBsdStableVersion = None    # latest *announced* -release, undotted (e.g. "80")
gOpenBsdCurrentVersion = dict() # -current/snapshots version per architecture, undotted

#
# METHODS
#
def debug(s):
    global gVerboseLogs
    if gVerboseLogs:
        print(s)


def warn(s):
    print("WARNING: %s" % s)


def error(s):
    raise Exception(s)


def containsWhitespace(s):
    return True in [c in s for c in string.whitespace]
    
        
def replaceVariablesInString(text, varSubs):
    varSubs = dict((re.escape(k), v) for k, v in varSubs.items()) 
    pattern = re.compile("|".join(varSubs.keys()))
    return pattern.sub(lambda m: varSubs[re.escape(m.group(0))], text)
    

def makeDirIfNeeded(path):
    os.makedirs(path, exist_ok = True)
    

def assertNotRootUser():
    assert os.geteuid() > 0, "It is not safe to invoke this script as root. Re-run it as a normal user."

    
def sha256(path):
    debug("SHA256 %s..." % path)
    hasher = hashlib.sha256()
    with open(path,"rb") as f:
        # Read and update hash string value in blocks of 4K
        for byte_block in iter(lambda: f.read(SHA256_READ_CHUNK_SIZE),b""):
            hasher.update(byte_block)
        sha256 = hasher.hexdigest()
    debug("... %s" % sha256)
    return sha256


def isIPv4(ip: str) -> bool:
    try:
        return True if type(ip_address(ip)) is IPv4Address else False
    except ValueError:
        return False


def isMAC(mac: str) -> bool:
    return re.match("[0-9a-f]{2}([-:]?)[0-9a-f]{2}(\\1[0-9a-f]{2}){4}$", mac.lower())


def isDomainName(domain: str) -> bool:
    pattern = re.compile(
        r'^(([a-zA-Z]{1})|([a-zA-Z]{1}[a-zA-Z]{1})|'
        r'([a-zA-Z]{1}[0-9]{1})|([0-9]{1}[a-zA-Z]{1})|'
        r'([a-zA-Z0-9][-_.a-zA-Z0-9]{0,61}[a-zA-Z0-9]))\.'
        r'([a-zA-Z]{2,13}|[a-zA-Z0-9-]{2,30}.[a-zA-Z]{2,3})$'
    )
    return pattern.match(domain)


def loadCSV(relpath):
    global gCsvCache
    if not os.path.isfile(relpath):
        error("No file found at %s" % relpath)
    
    if relpath in gCsvCache:
        csvAsListOfDicts = gCsvCache[relpath]
    else:
        # skip empty lines and comments
        validCSV = list()
        with open(relpath) as rawfile:
            for line in rawfile:
                stripped_line = line.strip()
                if len(stripped_line) > 0 and not stripped_line.startswith(CSV_COMMENT_START):
                    validCSV.append(stripped_line)
        
        # use CSV parser to return a list of dictionaries
        csvAsListOfDicts = list()
        for rawRow in csv.DictReader(validCSV):
            # strip surrounding whitespace on keys & values
            row = dict()
            for k,v in rawRow.items():
                row[k.strip()] = v.strip()

            csvAsListOfDicts.append(row)

        gCsvCache[relpath] = csvAsListOfDicts
        
    return csvAsListOfDicts


def loadJSON(path):
    jsonDict = None
    with open(path, "r") as jsonFile:
        jsonDict = json.load(jsonFile)
    jsonDict.pop(JSON_COMMENT_KEY, None) # remove comment keys, if any
    return jsonDict 


def isExplicitVersion(flavor):
    # True when OSFLAVOR is an explicit version number (e.g. '68' for 6.8) rather
    # than a flavor name ('stable' or 'current') that need to be resolved.
    return re.fullmatch(r'\d{2,3}', flavor) is not None


def _httpGetText(url):
    # Lightweight GET for version detection; the heavy fileset downloads live in
    # masterDisks. Short timeout so detection can't hang a build.
    try:
        with urllib.request.urlopen(url, timeout=30) as response:
            return response.read().decode("utf-8", "replace")
    except (urllib.error.URLError, http.client.HTTPException, OSError) as e:
        error("Can't reach '%s' to determine the OpenBSD version: %s" % (url, e))


def _versionFromSignifyComment(sigText):
    # A mirror SHA256.sig opens with the signing-key name, e.g.
    #   untrusted comment: verify with openbsd-80-base.pub
    # whose embedded digits are the authoritative, per-cycle version number.
    match = re.search(r"openbsd-(\d{2,3})-base\.pub", sigText)
    return match.group(1) if match else None


def _detectAnnouncedStableVersion():
    # 'stable' is the release OpenBSD has officially ANNOUNCED, read from the
    # project homepage ("The current release is OpenBSD X.Y"). The homepage flips
    # on release day, so it does not jump ahead while the next release is merely
    # pre-staged on the mirrors.
    text = re.sub(r"<[^>]+>", " ", _httpGetText(OPENBSD_HOMEPAGE_URL))
    match = re.search(r"current release is\s+OpenBSD\s+(\d+)\.(\d+)", text, re.IGNORECASE)
    if not match:
        error("Couldn't find the current OpenBSD release on %s" % OPENBSD_HOMEPAGE_URL)
    # Only <major>.<minor> with a one- or two-digit major and a one-digit minor is taken as a release number
    if len(match.group(1)) > 2 or len(match.group(2)) != 1:
        error("%s announces 'OpenBSD %s.%s', which is not a release number of the form <major>.<minor> with a one- or two-digit major and a one-digit minor" % (OPENBSD_HOMEPAGE_URL, match.group(1), match.group(2)))
    undotted = match.group(1) + match.group(2)
    # Best-effort cross-check: the mirror should carry that release, signed with
    # the matching key. A mismatch only warns; the homepage is authoritative for
    # 'stable', and a truly missing release would abort at download time.
    try:
        sigUrl = urllib.parse.urljoin(MIRROR_ROOT_HTTP_URL, "%s/%s/%s"
                                      % (dottedVersion(undotted), OPENBSD_DETECTION_ARCH, OPENBSD_SHA256_SIG_FILENAME))
        with urllib.request.urlopen(sigUrl, timeout=30) as response:
            mirrorVersion = _versionFromSignifyComment(response.read().decode("utf-8", "replace"))
        if mirrorVersion != undotted:
            warn("openbsd.org announces OpenBSD %s but the mirror's signature says %r"
                 % (dottedVersion(undotted), mirrorVersion))
    except (urllib.error.URLError, http.client.HTTPException, OSError) as e:
        warn("Couldn't cross-check the announced OpenBSD release against '%s': %s" % (sigUrl, e))
    return undotted


def _detectCurrentSnapshotVersion(arch):
    # 'current' is the latest snapshot for one architecture. Its version number
    # is read from that architecture's snapshot directory (the same directory
    # its sets are downloaded from). After a release, snapshots keep the
    # released number until -current moves to the next -beta (e.g., 7.1 ships,
    # snapshots stay base71 until 7.2-beta), and each architecture's snapshots
    # pick up a new number in their own time.
    sigUrl = urllib.parse.urljoin(MIRROR_ROOT_HTTP_URL, "%s/%s/%s" % (OPENBSD_CURRENT_DIRNAME, arch, OPENBSD_SHA256_SIG_FILENAME))
    version = _versionFromSignifyComment(_httpGetText(sigUrl))
    if version is None:
        error("Couldn't determine the OpenBSD -current version from %s" % sigUrl)
    return version

def openBSDVersion(hostdef):
    # Resolve a host's OSFLAVOR to a concrete OpenBSD version. 'stable' and
    # 'current' are found authoritatively via OpenBSD's homepage and mirror.
    global gOpenBsdStableVersion
    flavor = hostdef[HOSTMAP_FIELD_OSFLAVOR]
    if isExplicitVersion(flavor):
        return flavor
    elif flavor == OSFLAVOR_STABLE:
        if gOpenBsdStableVersion is None:
            gOpenBsdStableVersion = _detectAnnouncedStableVersion()
        return gOpenBsdStableVersion
    elif flavor == OSFLAVOR_CURRENT:
        arch = sysArchNameForBoard(hostdef[HOSTMAP_FIELD_BOARD])
        if arch not in gOpenBsdCurrentVersion:
            gOpenBsdCurrentVersion[arch] = _detectCurrentSnapshotVersion(arch)
        return gOpenBsdCurrentVersion[arch]
    else:
        error("Unknown OpenBSD flavor '%s'" % flavor)

    
def dottedVersion(undottedVersionString):
    # Minor is always a single digit (OpenBSD rolls X.9 -> (X+1).0), so the last
    # digit is the minor and everything before it is the major: 79->7.9, 80->8.0,
    # 100->10.0.
    return undottedVersionString[:-1] + '.' + undottedVersionString[-1]


def copyFileIfNeeded(srcPath, dstPath):
    needsCopy = True

    if os.path.isfile(dstPath):
        if os.path.getsize(srcPath) == os.path.getsize(dstPath):
            if sha256(srcPath) == sha256(dstPath):
                needsCopy = False

    debug("Copy %s -> %s" % (srcPath, dstPath))            
    if needsCopy:
        try:
            shutil.copyfile(srcPath, dstPath)
        except PermissionError:
            os.remove(dstPath)
            shutil.copyfile(srcPath, dstPath)
    else:
        debug("  (Skipping)")


def getHostDefinition(hostname):    
    # find host in hostmap
    global gHostMap
    for hostdef in gHostMap:
        if hostdef[HOSTMAP_FIELD_HOSTNAME] == hostname:
            return hostdef
    return None
    

def loadBoardmap():
    global gBoardmap
    if gBoardmap is None:
        gBoardmap = dict()
        boardmapList = loadCSV(BOARDMAP_FILENAME)
        for boardEntry in boardmapList:
            boardName = boardEntry[BOARDMAP_FIELD_BOARDNAME]
            if boardName in gBoardmap:
                error("Board name '%s' has multiple entries in '%s'." % ( boardName, BOARDMAP_FILENAME))
            
            # Add image flash options fron board/_FLASHOPTIONS.json, if present
            flashOptionsFilePath = os.path.join(os.path.join(DOMAIN_BOARD, boardName), FLASHOPTIONS_FILENAME)
            if os.path.isfile(flashOptionsFilePath):
                with open(flashOptionsFilePath, "r") as flashOptionsFile:
                    boardEntry[BOARDMAP_FIELD_FLASH_OPTIONS] = json.load(flashOptionsFile)

            gBoardmap[boardName] = boardEntry
    return gBoardmap


def getBoardConfiguration(boardname):
    boardmap = loadBoardmap()
    if boardname not in boardmap:
        error("Board '%s' is not defined in '%s' (known boards: %s)" % (boardname, BOARDMAP_FILENAME, ", ".join(sorted(boardmap)) or "none"))
    return boardmap[boardname]


def sysArchNameForBoard(boardname):
    return getBoardConfiguration(boardname)[BOARDMAP_FIELD_SYSARCH]


def pkgArchNameForBoard(boardname):
    return getBoardConfiguration(boardname)[BOARDMAP_FIELD_PKGARCH]


def bootloaderBoardNameForBoard(boardname):
    return getBoardConfiguration(boardname)[BOARDMAP_FIELD_BOOTLOADER_BOARDNAME]


def installImageNameInfixForBoard(boardname):
    return getBoardConfiguration(boardname)[BOARDMAP_FIELD_IMAGE_INFIX]


def installImageFlashOptionsForBoard(boardname):
    installImageFlashOptions = None
    flashOptions = getBoardConfiguration(boardname).get(BOARDMAP_FIELD_FLASH_OPTIONS, None)
    if flashOptions:
        installImageFlashOptions = flashOptions['images']
    return installImageFlashOptions


def rootRelativePathForDomainResource(domain, hostdef, domainRelativePath):
    # strip a leading / so that os.path.join() doesn't incorrectly discard preceding path components
    if domainRelativePath.startswith('/'):
        domainRelativePath = domainRelativePath[1:]
    domainPathMapping = {
        DOMAIN_COMMON : os.path.join(DOMAIN_COMMON, domainRelativePath),
        DOMAIN_REALM  : os.path.join(DOMAIN_REALM,  hostdef[HOSTMAP_FIELD_REALM], domainRelativePath),
        DOMAIN_ROLE   : os.path.join(DOMAIN_ROLE,   hostdef[HOSTMAP_FIELD_ROLE], domainRelativePath),
        DOMAIN_BOARD  : os.path.join(DOMAIN_BOARD,  hostdef[HOSTMAP_FIELD_BOARD], domainRelativePath),
        DOMAIN_HOST   : os.path.join(DOMAIN_HOST,   hostdef[HOSTMAP_FIELD_HOSTNAME], domainRelativePath),
    }
    return domainPathMapping.get(domain, None)


def printHostConfigurationForDefinition(hostdef):
    board = hostdef[HOSTMAP_FIELD_BOARD]
    print("\n========= HOST CONFIGURATION =========")
    print("|        Hostname:  %s" % hostdef[HOSTMAP_FIELD_HOSTNAME])
    print("|            Role:  %s" % hostdef[HOSTMAP_FIELD_ROLE])
    print("|        Hardware:  %s (%s)" % (board, bootloaderBoardNameForBoard(board)))
    print("|  OpenBSD Flavor:  %s (%s / %s)" % (hostdef[HOSTMAP_FIELD_OSFLAVOR], sysArchNameForBoard(board), pkgArchNameForBoard(board)))
    print("|      IP Address:  %s" % hostdef[HOSTMAP_FIELD_ADMIN_IP])
    print("|     MAC Address:  %s" % hostdef[HOSTMAP_FIELD_MACADDR])
    print("|    Host Options:  %s" % hostdef[HOSTMAP_FIELD_OPTIONS_DICT])
    print("======================================\n")


def configValue(key):
    global gConfig
    return gConfig.get(key)


def locateConfigDirectory():    
    # Determine where the oort-config directory lives. The path can be specified in several ways.
    # Check in order of precedence:
    # 1. The -c / --config-dir command line argument
    # 2. The OORTCONFIGDIR environment variable
    # 3. An .oortconfigpath file in user's home directory, containing the path to oort-config
    # 4. An .oortconfig directory existing in the user's home directory containing the actual configuration
    debug("All CLI args: %r" % OortArgs().getArgs())

    # 1. The -c / --config-dir command line argument
    configDirPath = OortArgs().get('config_dir')
    debug("configDirPath = %r" % configDirPath)
    if configDirPath is not None:
        configDirPath = os.path.expanduser(configDirPath)
        assert os.path.isdir(configDirPath), configDirPath + " is not a valid oort-config directory path"
        return configDirPath

    # 2. The OORTCONFIGDIR environment variable
    configDirPath = os.getenv(CONFIG_DIR_ENV_VAR_NAME)
    if configDirPath is not None:
        configDirPath = os.path.expanduser(configDirPath)
        assert os.path.isdir(configDirPath), "The environment variable " + CONFIG_DIR_ENV_VAR_NAME + " does not contain a valid directory path"
        return configDirPath
        
    # 3. An .oortconfigpath file in user's home directory, containing the path to oort-config
    configDirPathAlias = os.path.expanduser(os.path.join("~", CONFIG_DIR_ALIAS_FILENAME))
    if os.path.isfile(configDirPathAlias):
        with open(configDirPathAlias, "r") as configDirPathAliasFile:
            configDirPath = configDirPathAliasFile.read().strip()
    if configDirPath is not None:
        assert os.path.isdir(configDirPath), "The file ~/" + CONFIG_DIR_ALIAS_FILENAME + " does not contain a valid directory path"
        return configDirPath
    
    # 4. An .oortconfig directory existing in the user's home directory containing the actual configuration
    configDirPath = os.path.expanduser(os.path.join("~", CONFIG_DIR_DOT_DIRNAME))
    if os.path.isdir(configDirPath):
        return configDirPath
    
    return None


def readConfigFile():
    global gConfig
    
    # Read global config file
    configFilename = CONFIG_FILE_BASE_NAME + '.' + CONFIG_FILE_EXTENSION
    configFilePath = os.path.abspath(configFilename)
    debug("Reading global config file %s" % configFilePath)
    assert os.path.isfile(configFilename), "No readable configuration file at " + configFilePath
    gConfig = loadJSON(configFilename)
    
    # Read host-local config file, if present
    localConfig = dict()
    localHostname = socket.gethostname()
    assert localHostname is not None and len(localHostname) > 0, "Couldn't determine local hostname"
    debug("Local hostname: %s" % localHostname)    
    configFilename = CONFIG_FILE_BASE_NAME + '-' + localHostname + '.' + CONFIG_FILE_EXTENSION
    if os.path.isfile(configFilename):
        debug("Reading local config file %s" % os.path.abspath(configFilename))
        localConfig = loadJSON(configFilename)

    # Merge configs
    gConfig = gConfig | localConfig
    debug("Merged config: %r" % gConfig)

    #
    # Set other global settings from config file
    #
    
    ### Configuration file path
    gConfig[CONFIG_KEY_CONFIGPATH] = configFilePath
    
    ### Build root path
    # Can be specified in config file(s) and/or overridden by -b / --build-dir command line argument
    buildRootPath = OortArgs().get('build_dir') or gConfig.get(CONFIG_KEY_BUILD_ROOT_PATH)
    assert buildRootPath is not None, "You must specify a build products directory via the -b / --build-dir argument or in the OORT configuration file ('build-dir' key)"
    buildRootPath = os.path.expanduser(buildRootPath)
    gConfig[CONFIG_KEY_BUILD_ROOT_PATH] = buildRootPath
    debug("Build Root Path:  %s" % buildRootPath)
    
    ### Executable path
    execPath = os.path.realpath(os.path.abspath(os.path.dirname(__file__)))
    gConfig[CONFIG_KEY_EXECUTABLES_PATH] = execPath
    debug("Executable Path:  %s" % execPath)


def validateHostmap():
    for d in gHostMap:
        hostname = d[HOSTMAP_FIELD_HOSTNAME]
        realm = d[HOSTMAP_FIELD_REALM]
        role = d[HOSTMAP_FIELD_ROLE]
        flavor = d[HOSTMAP_FIELD_OSFLAVOR]
        board = d[HOSTMAP_FIELD_BOARD]
        ip = d[HOSTMAP_FIELD_ADMIN_IP]
        mac = d[HOSTMAP_FIELD_MACADDR]
        assert(len(hostname) > 0 and not containsWhitespace(hostname))
        assert(   len(realm) > 0 and not containsWhitespace(realm))
        assert(    len(role) > 0 and not containsWhitespace(role))
        assert(  len(flavor) > 0 and not containsWhitespace(flavor))
        assert(      len(ip) > 0 and not containsWhitespace(ip) and isIPv4(ip))
        assert(     len(mac) > 0 and not containsWhitespace(mac) and isMAC(mac))


def loadHostOptions():
    for host in gHostMap:
        host[HOSTMAP_FIELD_OPTIONS_DICT] = dict()
        for domain in DOMAINS:
            hostOptionsFilepath = rootRelativePathForDomainResource(domain, host, HOSTOPTIONS_FILENAME)
            if os.path.isfile(hostOptionsFilepath):
                host[HOSTMAP_FIELD_OPTIONS_DICT].update(loadJSON(hostOptionsFilepath))


def hostOptionsValue(hostname, key, defaultValue = None):
    return next((host for host in gHostMap if host[HOSTMAP_FIELD_HOSTNAME] == hostname), dict()).get(HOSTMAP_FIELD_OPTIONS_DICT, dict()).get(key, defaultValue)


def oortVersion():
    # git description of oort repo, or 'unknown' when running outside of a checkout
    try:
        result = subprocess.run(["git", "-C", gConfig[CONFIG_KEY_EXECUTABLES_PATH], "describe", "--always", "--dirty", "--tags"],
                                capture_output=True, encoding="utf-8", timeout=10)
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return "unknown"


def getOperationalModeFromParsedArgs(args: dict):
    if args.list_hosts is True:
        return "list_hosts"
    if getattr(args, "dump_config", False) is True:
        return "dump_config"
    
    return "default"


def dumpConfigAndExit():
    dump = {
        "oort-version": oortVersion(),
        "config": gConfig,
        "boards": loadBoardmap(),
        "hosts": gHostMap,
    }
    print(json.dumps(dump, indent=2, sort_keys=True, default=str))
    exit()


def listHostsAndExit():
    print("Available hosts:")
    
    for host in sorted(gHostMap, key=lambda x: x[HOSTMAP_FIELD_HOSTNAME]):
        if host[HOSTMAP_FIELD_ROLE] != HOST_ROLE_VIRTUAL:
            print("    %s" % host[HOSTMAP_FIELD_HOSTNAME])
    
    exit()


def OortInit(argParser: OortArgs):
    assert not platform.system() == 'Windows', "OORT is unsafe to run on Windows"

    assertNotRootUser()

    # Apply the requested log verbosity before anything else can log
    global gVerboseLogs
    gVerboseLogs = (argParser.get('verbosity') or 0) >= 2 and not argParser.get('dump_config')

    # Identify what OS we are running on and initialize the OS-specific layer
    machdepInit()
    
    # Find the oort-config directory
    configDirPath = locateConfigDirectory()
    assert configDirPath and os.path.isdir(configDirPath), "A valid oort-config directory could not be found. You must specify its absolute path via the -c/--config-dir argument, the " + CONFIG_DIR_ENV_VAR_NAME + " environment variable, or the ~/" + CONFIG_DIR_ALIAS_FILENAME + " file, or by storing your configuration in the ~/" + CONFIG_DIR_DOT_DIRNAME + " directory."

    # Change current directory to oort-config directory
    os.chdir(configDirPath)

    # Get user-configurable settings
    readConfigFile()

    # Determine if we should run the tool as normal or perform another action instead
    userOptions = argParser.getArgs()
    mode = getOperationalModeFromParsedArgs(userOptions)

    # The deprecated RELEASE.txt from older OORT versions is no longer consulted
    if mode != "dump_config" and os.path.isfile(OPENBSD_VERSION_FILENAME):
        warn("'%s' in oort-config is no longer read (each host's OSFLAVOR in '%s' sets its OpenBSD version) and can be deleted" % (OPENBSD_VERSION_FILENAME, HOSTMAP_FILENAME))

    # Load host definitions
    if mode != "dump_config":
        print("Loading host definitions...")
    global gHostMap
    gHostMap = loadCSV(HOSTMAP_FILENAME)
    validateHostmap()
    loadHostOptions()

    # Run as normal or dump & exit    
    if mode == "default":
        pass
    elif mode == "list_hosts":
        listHostsAndExit()
    elif mode == "dump_config":
        dumpConfigAndExit()
    
    return userOptions
