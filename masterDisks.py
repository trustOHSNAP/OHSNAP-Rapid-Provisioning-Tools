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
# masterDisks.py #
##################

PROGRAM_DESCRIPTION = 'Generate installation boot disk and set packages disk for one or more hosts'


# INTERNAL LIBRARIES
from OortArgs import OortArgs # must come first
from OortCommon import *
import OortCommon
from createSiteFiles import generateSitePackage, autoinstallConfigurationRootPathForHost


# STANDARD LIBRARIES
import base64
import http.client
import io
from pathlib import Path
from urllib.parse import urljoin
import shutil
import subprocess
import tarfile
import tempfile
import urllib.error
import urllib.request


# EXTERNAL LIBRARIES
# PycURL is preferred for downloads but optional: hosts without it fall back
# to a urllib implementation (see downloadResumableUrlWithUrllib()).
try:
    import pycurl
except ImportError:
    pycurl = None


#
# CONSTANTS
#
DOWNLOAD_ROOT_NAME =        "mirror"
STAGING_ROOT_NAME =         "staging"
NETBOOT_ROOT_NAME =         "netroot"
NETBOOT_RUNTIME_NAME =      "netboot"

STAGING_INSTALLDISK_NAME =  "install_boot_disk"
STAGING_SETSDISK_NAME =     "sets_packages_disk"

MIRROR_ROOT_HTTP_URL=       'https://cdn.openbsd.org/pub/OpenBSD/'

HASH_FILENAME =             "SHA256"
HASH_SIGNED_FILENAME =      "SHA256.sig"
BUILDINFO_FILENAME =        "BUILDINFO"
INSTALL_IMAGE_BASENAME =    'miniroot'
INSTALL_IMAGE_EXTENSION =   '.img'

USES_PYCURL = pycurl is not None

SET_PACKAGE_DIR_LISTING_FILENAME = "index.txt"

SET_PACKAGE_NAMES = [
    "bsd",
    "bsd.mp",
    "bsd.rd",
    "base%VERSION.tgz",
    "comp%VERSION.tgz",
    "game%VERSION.tgz",
    "man%VERSION.tgz",
    "xbase%VERSION.tgz",
    "xfont%VERSION.tgz",
    "xserv%VERSION.tgz",
    "xshare%VERSION.tgz"
]

# some architectures may not have these
SET_PACKAGE_OPTIONAL_NAMES = [
    "bsd.mp"
]

#
# Bootloader packages
#

# Where a package installs its per-board bootloader files (board subdirectory
# name comes from BOARDMAP.csv's BOOTLOADER_BOARD_NAME column).
UBOOT_TAR_BOARD_PARENT_PATH = 'share/u-boot/'

UBOOT_PACKAGE_PATTERN_AARCH64 = r'u-boot-aarch64-[-\w.]+\.tgz'
UBOOT_PACKAGE_PATTERN_ARM =     r'u-boot-arm-[-\w.]+\.tgz'
UBOOT_PACKAGE_PATTERN_RK3328 =  r'u-boot-rk3328-[-\w.]+\.tgz'

# Rockchip boot image placement, in 512-byte sectors, per the OpenBSD arm64
# installation notes: the first-stage loader at sector 64 and the second-stage
# FIT image at sector 16384. Newer u-boot packages ship both pre-concatenated
# as u-boot-rockchip.bin, which goes at sector 64.
ROCKCHIP_FILES_SPLIT = {
    'idbloader.img': { 'ddOptions': { 'seek': '64' } },
    'u-boot.itb':    { 'ddOptions': { 'seek': '16384' } },
}
ROCKCHIP_FILES_COMBINED = {
    'u-boot-rockchip.bin': { 'ddOptions': { 'seek': '64' } },
}

# Candidate bootloader packages per board, tried in order against the mirror's
# package SHA256 listing; the first package that exists on the mirror wins.
# Each candidate has:
#   'pattern': regex matched against package filenames in the SHA256 listing
#   'arch':    the packages/<arch>/ directory to look in (arm32 and riscv64
#              u-boot packages live under aarch64 on the mirrors)
#   'files':   { filename under share/u-boot/<BOOTLOADER_BOARD_NAME>/ :
#                { 'ddOptions': default dd(1) options for flashing } }
# A board's _BOOTLOADER.json in oort-config (board/<BOARDNAME>/_BOOTLOADER.json,
# containing {"packages": [ ...same structure... ]}) replaces these defaults, and
# a board's _FLASHOPTIONS.json entry for a file replaces that file's dd options
# as a whole.
DEFAULT_BOOTLOADER_PACKAGES = {
    # OpenBSD 7.9 moved the RK3328 boards out of u-boot-aarch64 into their own
    # u-boot-rk3328 package, which only ships the combined image.
    # Older releases are served by the fallback entry.
    'rock64': [
        { 'pattern': UBOOT_PACKAGE_PATTERN_RK3328,  'arch': 'aarch64', 'files': ROCKCHIP_FILES_COMBINED },
        { 'pattern': UBOOT_PACKAGE_PATTERN_AARCH64, 'arch': 'aarch64', 'files': ROCKCHIP_FILES_SPLIT },
    ],
    'rockpi4': [
        { 'pattern': UBOOT_PACKAGE_PATTERN_AARCH64, 'arch': 'aarch64', 'files': ROCKCHIP_FILES_SPLIT },
    ],
    'rockpro64': [
        { 'pattern': UBOOT_PACKAGE_PATTERN_AARCH64, 'arch': 'aarch64', 'files': ROCKCHIP_FILES_SPLIT },
    ],
    'pinebookpro': [
        { 'pattern': UBOOT_PACKAGE_PATTERN_AARCH64, 'arch': 'aarch64', 'files': ROCKCHIP_FILES_SPLIT },
    ],
    'beagleboneblack': [
        { 'pattern': UBOOT_PACKAGE_PATTERN_ARM, 'arch': 'aarch64', 'files': { 'MLO': dict(), 'u-boot.img': dict() } },
    ],
}

BOOTLOADER_PACKAGE_LABEL = 'u-boot'

# HTTP response codes
HTTP_OK = 200
HTTP_PARTIAL_CONTENT = 206
HTTP_NOT_FOUND = 404
HTTP_CONTINUABLE_RESPONSE_CODES = [
    HTTP_OK,
    HTTP_PARTIAL_CONTENT
]

#
# GLOBAL VARIABLES
#
# Persistent
gVerifiedDownloads = set()
gBootloaderPackageInfoCache = dict()
# Per-host... must be reset!
gMissingOptionalPackageNames = dict()


#
# METHODS
#
def prepareDownloadDirectories(hostdef, buildRootPath):
    print("Preparing download directory tree in '%s'..." % buildRootPath)
    
    dlRootDirPath = os.path.join(buildRootPath, DOWNLOAD_ROOT_NAME)
    debug("Creating top-level download directory '%s'..." % dlRootDirPath)
    makeDirIfNeeded(dlRootDirPath)

    flavor = hostdef[HOSTMAP_FIELD_OSFLAVOR]
    if flavor == OSFLAVOR_STABLE or isExplicitVersion(flavor):
        flavorDirName = openBSDVersion(hostdef)
    elif flavor == OSFLAVOR_CURRENT:
        flavorDirName = OPENBSD_CURRENT_DIRNAME
    else:
        error("Unknown OpenBSD flavor '%s'" % flavor)
        
    flavorDirPath = os.path.join(dlRootDirPath, flavorDirName)
    debug("Creating flavor download directory '%s'..." % flavorDirPath)
    makeDirIfNeeded(flavorDirPath)

    sysArch = sysArchNameForBoard(hostdef[HOSTMAP_FIELD_BOARD])
    pkgArch = pkgArchNameForBoard(hostdef[HOSTMAP_FIELD_BOARD])
    
    sysDirPath = os.path.join(flavorDirPath, sysArch)
    debug("Creating sysarch download directory '%s'..." % sysDirPath)
    makeDirIfNeeded(sysDirPath)

    pkgDirPath = os.path.join(flavorDirPath, OPENBSD_PACKAGES_DIRNAME, pkgArch)
    debug("Creating pkg download directory '%s'..." % pkgDirPath)
    makeDirIfNeeded(pkgDirPath)

    return {
        'system': sysDirPath,
        'package': pkgDirPath
    }


def prepareStagingDirectories(hostdef, buildRootPath):
    print("Preparing staging directory tree in '%s'..." % buildRootPath)
    
    stageRootDirPath = os.path.join(buildRootPath, STAGING_ROOT_NAME)
    debug("Creating top-level staging directory '%s'..." % stageRootDirPath)
    makeDirIfNeeded(stageRootDirPath)
    
    stageDirPath = os.path.join(stageRootDirPath, hostdef[HOSTMAP_FIELD_HOSTNAME])
    debug("Creating host staging directory '%s'..." % stageDirPath)
    makeDirIfNeeded(stageDirPath)
    
    installDirPath = os.path.join(stageDirPath, STAGING_INSTALLDISK_NAME)
    debug("Creating install-boot disk staging directory '%s'..." % installDirPath)
    makeDirIfNeeded(installDirPath)
    
    setsDirPath = os.path.join(stageDirPath, STAGING_SETSDISK_NAME)
    debug("Creating sets/packages disk staging directory '%s'..." % setsDirPath)
    makeDirIfNeeded(setsDirPath)
    
    return {
        'install': installDirPath,
        'sets': setsDirPath
    }


def prepareNetbootDirectories(hostdef, buildRootPath):
    print("Preparing netboot directory tree in '%s'..." % buildRootPath)
    
    netbootRuntimeDirPath = os.path.join(buildRootPath, NETBOOT_RUNTIME_NAME)
    debug("Creating netboot runtime directory '%s'..." % netbootRuntimeDirPath)
    makeDirIfNeeded(netbootRuntimeDirPath)
    
    netbootFsrootDirPath = os.path.join(netbootRuntimeDirPath, NETBOOT_ROOT_NAME)
    debug("Creating netboot fileroot directory '%s'..." % netbootFsrootDirPath)
    makeDirIfNeeded(netbootFsrootDirPath)
    
    netbootHostDirPath = os.path.join(netbootFsrootDirPath, hostdef[HOSTMAP_FIELD_HOSTNAME])
    debug("Creating netboot host-specific directory '%s'..." % netbootHostDirPath)
    makeDirIfNeeded(netbootHostDirPath)
    
    return {
        'netboot_runtime': netbootRuntimeDirPath,
        'netboot_root': netbootFsrootDirPath,
        'netboot_host': netbootHostDirPath,
    }


def lookupFilenameInSHA256DirectoryTable(hashFilePath, targetFilename):
    patternMatch = matchFilenamePatternInSHA256DirectoryTable(hashFilePath, targetFilename)
    return patternMatch['hash'] if patternMatch is not None else None

    
def matchFilenamePatternInSHA256DirectoryTable(hashFilePath, targetFilenamePattern):
    debug("matching pattern %s in %s" % (targetFilenamePattern, hashFilePath))
    result = dict()  # keys: 'filename', 'hash'
    sha256 = None
    matchedFilename = None
    with open(hashFilePath, "r") as hashFile:
        for line in hashFile:
            line = line.strip()
            # first check for hashes written in hexadecimal format
            debug("checking line %s" % line)
            lineSearch = re.search(r'^SHA256 \(([+\w._-]+)\) = ([0-9A-Fa-f]{64})$', line, re.IGNORECASE)
            if lineSearch:
                lineFilename = lineSearch.group(1)
                filenameScan = re.search('(' + targetFilenamePattern + ')', lineFilename)
                if filenameScan:
                    matchedFilename = filenameScan.group(1)
                    sha256 = lineSearch.group(2)
                    break
            else:
                # if not found, check again in Base64 format
                lineSearch = re.search(r'^SHA256 \(([+\w._-]+)\) = ([/\w=+]{44})$', line, re.IGNORECASE)
                if lineSearch:
                    lineFilename = lineSearch.group(1)
                    filenameScan = re.search('(' + targetFilenamePattern + ')', lineFilename)
                    if filenameScan:
                        matchedFilename = filenameScan.group(1)
                        sha256 = base64.b64decode(lineSearch.group(2)).hex()
                        break
    debug("lookup %s: %s -> %s = %s" % (hashFilePath, targetFilenamePattern, matchedFilename, sha256))
    if matchedFilename is not None and sha256 is not None:
        result['hash'] = sha256
        result['filename'] = matchedFilename
    else:
        result = None
    return result


def urlForHostInstallSets(hostdef):
    # Determine release number and URL for system install sets
    flavor = hostdef[HOSTMAP_FIELD_OSFLAVOR]
    if flavor == OSFLAVOR_STABLE or isExplicitVersion(flavor):
        setsRemoteDirName = dottedVersion(openBSDVersion(hostdef))
    elif flavor == OSFLAVOR_CURRENT:
        setsRemoteDirName = OPENBSD_CURRENT_DIRNAME
    else:
        error("Unknown OpenBSD flavor '%s'" % flavor)

    setsUrl = urljoin(MIRROR_ROOT_HTTP_URL, setsRemoteDirName + '/')
    debug("setsUrl = %s" % setsUrl)
    return setsUrl


# Return the candidate bootloader packages for a board, in priority order.
# A board/<BOARDNAME>/_BOOTLOADER.json file in oort-config takes precedence
# over the built-in DEFAULT_BOOTLOADER_PACKAGES table, so users can support
# boards (or new package layouts) without modifying OORT itself.
def bootloaderCandidatesForBoard(boardName):
    overridePath = os.path.join(DOMAIN_BOARD, boardName, BOOTLOADER_FILENAME)
    if os.path.isfile(overridePath):
        debug("Loading bootloader package candidates from '%s'" % overridePath)
        with open(overridePath, "r") as overrideFile:
            override = json.load(overrideFile)
        if not isinstance(override, dict):
            error("'%s' must hold a JSON object with a 'packages' list" % overridePath)
        candidates = override.get('packages')
        source = overridePath
    else:
        candidates = DEFAULT_BOOTLOADER_PACKAGES.get(boardName)
        source = "built-in board table"
        if candidates is None:
            error("No bootloader package found for board '%s'. Describe it in '%s' (see 'Bootloader packages' in README.md), or clear the board's %s in %s if no bootloader is necessary." % (boardName, overridePath, BOARDMAP_FIELD_BOOTLOADER_BOARDNAME, BOARDMAP_FILENAME))

    if not isinstance(candidates, list) or len(candidates) == 0:
        error("Bootloader package list for board '%s' in %s must be a non-empty list" % (boardName, source))

    for candidate in candidates:
        if not isinstance(candidate, dict):
            error("Bootloader package candidate %r for board '%s' (from %s) must be a JSON object" % (candidate, boardName, source))
        for requiredKey in ('pattern', 'arch', 'files'):
            if requiredKey not in candidate:
                error("Bootloader package candidate %r for board '%s' (from %s) is missing the '%s' key" % (candidate, boardName, source, requiredKey))
        if not isinstance(candidate['pattern'], str):
            error("The 'pattern' '%s' of a bootloader package candidate for board '%s' (from %s) must be a string holding a regular expression" % (candidate['pattern'], boardName, source))

        # The pattern is matched as a group; see matchFilenamePatternInSHA256DirectoryTable()
        try:
            re.compile('(' + candidate['pattern'] + ')')
        except re.error as e:
            error("The 'pattern' '%s' of a bootloader package candidate for board '%s' (from %s) is not a valid regular expression: %s" % (candidate['pattern'], boardName, source, e))

        # The architecture becomes part of a mirror URL and of a local directory path
        if not isinstance(candidate['arch'], str) or re.fullmatch(r'[a-z0-9_]+', candidate['arch']) is None:
            error("The 'arch' '%s' of a bootloader package candidate for board '%s' (from %s) must be an OpenBSD architecture name, such as \"aarch64\"" % (candidate['arch'], boardName, source))
        if not isinstance(candidate['files'], dict) or len(candidate['files']) == 0:
            error("Bootloader package candidate for board '%s' (from %s) must list at least one file to extract" % (boardName, source))

        for fileName, fileOptions in candidate['files'].items():
            # The file name becomes part of a path inside the package and of a local path
            if '/' in fileName or fileName in ('', '.', '..'):
                error("The 'files' entry '%s' of a bootloader package candidate for board '%s' (from %s) must be a plain file name such as \"u-boot-rockchip.bin\"" % (fileName, boardName, source))
            if fileOptions is not None and not isinstance(fileOptions, dict):
                error("The 'files' entry '%s' of a bootloader package candidate for board '%s' (from %s) must be a JSON object such as {\"ddOptions\": {\"seek\": \"64\"}}" % (fileName, boardName, source))

            ddOptions = (fileOptions or dict()).get('ddOptions')
            if ddOptions is None:
                ddOptions = dict()
            if not isinstance(ddOptions, dict):
                error("The 'ddOptions' of '%s' for board '%s' (from %s) must be a JSON object, such as {\"seek\": \"64\"}" % (fileName, boardName, source))
            for ddOptionName, ddOptionValue in ddOptions.items():
                # A number is taken as its text, the way dd(1) gets it
                if isinstance(ddOptionValue, int) and not isinstance(ddOptionValue, bool):
                    ddOptions[ddOptionName] = str(ddOptionValue)
                elif not isinstance(ddOptionValue, str):
                    error("dd option '%s' of '%s' for board '%s' (from %s) must be a string, such as \"64\"" % (ddOptionName, fileName, boardName, source))

    return candidates


# Pick the bootloader package(s) to use for a host.
# Downloads the SHA256 listing of the candidates' packages/<arch>/ directories
# in turn (into packagesRootDirPath/<arch>/) and selects the first candidate
# present on the mirror; a candidate whose listing the mirror does not have is
# not present. The result is cached per host for the staging step.
# Returns a dict keyed by package label whose values have:
#   'filename', 'arch', 'url', 'downloadDir', 'files' (see
#   DEFAULT_BOOTLOADER_PACKAGES for 'files').
def resolveBootloaderPackagesForHost(hostdef, setsUrl, packagesRootDirPath):
    hostname = hostdef[HOSTMAP_FIELD_HOSTNAME]
    boardName = hostdef[HOSTMAP_FIELD_BOARD]
    resolved = dict()

    if bootloaderBoardNameForBoard(boardName):
        candidates = bootloaderCandidatesForBoard(boardName)
        pkgBaseUrl = urljoin(setsUrl, OPENBSD_PACKAGES_DIRNAME + '/')
        hashDownloadPathsByArch = dict()
        triedPatterns = list()

        for candidate in candidates:
            arch = candidate['arch']
            archPkgsUrl = urljoin(pkgBaseUrl, arch + '/')
            archPkgsDirPath = os.path.join(packagesRootDirPath, arch)
            if arch not in hashDownloadPathsByArch:
                makeDirIfNeeded(archPkgsDirPath)
                print("Getting %s package SHA256 hashes..." % arch)
                hashDownloadPath = os.path.join(archPkgsDirPath, HASH_FILENAME)
                # A listing the mirror does not have means none of its packages are there either
                if downloadUrl(urljoin(archPkgsUrl, HASH_FILENAME), hashDownloadPath, allowMissing=True):
                    downloadUrl(urljoin(archPkgsUrl, HASH_SIGNED_FILENAME), os.path.join(archPkgsDirPath, HASH_SIGNED_FILENAME))
                    hashDownloadPathsByArch[arch] = hashDownloadPath
                else:
                    debug("No %s package listing at %s" % (arch, archPkgsUrl))
                    hashDownloadPathsByArch[arch] = None

            triedPatterns.append("%s/%s" % (arch, candidate['pattern']))
            if hashDownloadPathsByArch[arch] is None:
                continue
            hashMatchResult = matchFilenamePatternInSHA256DirectoryTable(hashDownloadPathsByArch[arch], candidate['pattern'])
            if hashMatchResult is not None:
                pkgFilename = hashMatchResult['filename']
                debug("Bootloader package for '%s': %s (pattern %s)" % (hostname, pkgFilename, candidate['pattern']))
                resolved[BOOTLOADER_PACKAGE_LABEL] = {
                    'filename': pkgFilename,
                    'arch': arch,
                    'url': urljoin(archPkgsUrl, pkgFilename),
                    'downloadDir': archPkgsDirPath,
                    'files': candidate['files'],
                }
                break

        if len(resolved) == 0:
            error("Could not find a bootloader package for board '%s' at %s -- tried %s. Perhaps the package was moved or renamed, or the mirror is in the middle of being updated?" % (boardName, pkgBaseUrl, ", ".join(triedPatterns)))

    global gBootloaderPackageInfoCache
    gBootloaderPackageInfoCache[hostname] = resolved
    return resolved


# Return the bootloader package(s) previously resolved for a host by resolveBootloaderPackagesForHost()
def bootloaderPackagesInfoForHost(hostdef):
    hostname = hostdef[HOSTMAP_FIELD_HOSTNAME]
    if hostname not in gBootloaderPackageInfoCache:
        error("Bootloader packages for host '%s' have not been resolved; download the host's images first" % hostname)
    return gBootloaderPackageInfoCache[hostname]


# Download a small file completely, replacing destPath only on success.
# Returns True on success, False on an HTTP 404 error if allowMissing
# is enabled, and otherwise aborts the whole program.
def downloadUrl(url, destPath, allowMissing = False):
    debug("[download] %s -> %s" % (url, destPath))

    body = io.BytesIO()
    try:
        with urllib.request.urlopen(url) as response:
            shutil.copyfileobj(response, body)
            announcedLength = response.headers.get("Content-Length")
            isChunked = (response.headers.get("Transfer-Encoding") or "").lower() == "chunked"
    except urllib.error.HTTPError as e:
        if allowMissing and e.code == HTTP_NOT_FOUND:
            return False
        error("Can't download %s: HTTP %i %s" % (url, e.code, e.reason))
    except (urllib.error.URLError, http.client.HTTPException, OSError) as e:
        error("Can't download %s: %s" % (url, e))
    # A server that closes the connection early sends less than it announced.
    # As in http.client, a length that is not a non-negative number, or one
    # sent with a chunked body, is unknown
    try:
        announcedLength = None if isChunked else int(announcedLength)
    except (TypeError, ValueError):
        announcedLength = None
    receivedLength = len(body.getvalue())
    if announcedLength is not None and announcedLength >= 0 and receivedLength != announcedLength:
        error("Can't download %s: received %i of %i bytes" % (url, receivedLength, announcedLength))
    # An error writing the local file stops the run as such, not as the mirror's failure
    try:
        with open(destPath + ".part", "wb") as destFile:
            destFile.write(body.getvalue())
        os.replace(destPath + ".part", destPath)
    except OSError as e:
        error("Can't write '%s': %s" % (destPath, e))
    return True


# Return the size in bytes of a remote file per its Content-Length header (0 if unknown), or None if the mirror doesn't have the file.
def remoteContentLength(url):
    request = urllib.request.Request(url, method="HEAD")
    try:
        with urllib.request.urlopen(request) as response:
            try:
                return max(int(response.headers.get("Content-Length") or 0), 0)
            except ValueError:
                return 0
    except urllib.error.HTTPError as e:
        if e.code == HTTP_NOT_FOUND:
            return None
        error("Can't query %s: HTTP %i %s" % (url, e.code, e.reason))
    except (urllib.error.URLError, http.client.HTTPException, OSError) as e:
        error("Can't query %s: %s" % (url, e))
    

def callbackDownloadProgress(finalSize, currentSize, ignore1, ignore2):
    try:
        percent = float(currentSize)/float(finalSize)
    except:
        percent = 0
    sys.stdout.write("\r%s %3i%%" % ("Download Progress: ", percent*100))
    
    
def isDownloadRequired(filename, kind):
    required = True
    if kind == "sets_package":
        if filename in SET_PACKAGE_OPTIONAL_NAMES:
            required = False
    return required


# Resumable download for hosts without PycURL.
# Resumes with an HTTP Range request when a partial file exists and the
# server honors it (206); if the server ignores the Range (200) the file
# is rewritten from scratch. Returns False if the request or the transfer
# fails, True otherwise; a body shorter than its Content-Length (the server
# closing early) is not detected here and is left to the SHA256 check in
# downloadResumableUrlIfNeeded(). An error writing the local file stops the run.
def downloadResumableUrlWithUrllib(url, destPath):
    resumeFrom = os.path.getsize(destPath) if os.path.exists(destPath) else 0
    request = urllib.request.Request(url)
    if resumeFrom > 0:
        request.add_header("Range", "bytes=%i-" % resumeFrom)

    try:
        with urllib.request.urlopen(request) as response:
            if response.status == HTTP_PARTIAL_CONTENT:
                mode = "ab"
                done = resumeFrom
            elif response.status == HTTP_OK:
                mode = "wb"
                done = 0
            else:
                print("Failed to download %s; got HTTP response code %i" % (url, response.status))
                return False
            # A length that is not a number only leaves the progress display without a total
            try:
                total = done + int(response.headers.get("Content-Length") or 0)
            except ValueError:
                total = done
            # An error reading the response is the mirror's failure; an error
            # writing the local file stops the run
            readError = None
            try:
                with open(destPath, mode) as destFile:
                    while True:
                        try:
                            chunk = response.read(SHA256_READ_CHUNK_SIZE)
                        except (http.client.HTTPException, OSError) as e:
                            readError = e
                            break
                        if not chunk:
                            break
                        destFile.write(chunk)
                        done += len(chunk)
                        callbackDownloadProgress(total, done, 0, 0)
            except OSError as e:
                error("Can't write '%s': %s" % (destPath, e))
            if readError is not None:
                raise readError
    except urllib.error.HTTPError as e:
        print("Failed to download %s; got HTTP response code %i" % (url, e.code))
        if os.path.exists(destPath) and os.path.getsize(destPath) == 0:
            os.remove(destPath)
        return False
    except (urllib.error.URLError, http.client.HTTPException, OSError) as e:
        print("Failed to download %s: %s" % (url, e))
        if os.path.exists(destPath) and os.path.getsize(destPath) == 0:
            os.remove(destPath)
        return False

    print("") # newline after the progress callback's carriage returns
    return True


# 'kind' is an underscore-separated parameter combining the file's intended "usage"
# (i.e., one of the keys returned in prepareStagingDirectories()) and its "source"
# location (i.e., one of the keys returned in prepareDownloadDirectories()), e.g.,
# "install_system", "install_package", "sets_package"
def downloadResumableUrl(url, destPath, kind):
    debug("[rdownload][%s] %s -> %s" % (kind, url, destPath))

    downloadSucceeded = False
    
    if USES_PYCURL:
        c = pycurl.Curl()
        c.setopt(pycurl.URL, url)
        c.setopt(pycurl.FOLLOWLOCATION, 1)
        c.setopt(pycurl.MAXREDIRS, 5)
        c.setopt(pycurl.NOPROGRESS, False)
        c.setopt(pycurl.XFERINFOFUNCTION, callbackDownloadProgress)
        c.setopt(pycurl.FAILONERROR, 1)

        if os.path.exists(destPath):
            f = open(destPath, "ab")
            c.setopt(pycurl.RESUME_FROM, os.path.getsize(destPath))
        else:
            f = open(destPath, "wb")
        c.setopt(pycurl.WRITEDATA, f)
    
        try:
            c.perform()
        except:
            if os.path.getsize(destPath) == 0:
                os.remove(destPath)
        print("") # need a newline after c.perform()'s repeated invocations of callbackDownloadProgress()
        
        response = c.getinfo(pycurl.RESPONSE_CODE)
        if not response in HTTP_CONTINUABLE_RESPONSE_CODES:
            print("Failed to download %s; got HTTP response code %i" % (url, response))
            downloadSucceeded = False
        else:
            downloadSucceeded = True
    else:
        downloadSucceeded = downloadResumableUrlWithUrllib(url, destPath)

    if not downloadSucceeded:
        remoteFilename = os.path.basename(urllib.parse.urlsplit(url).path)
        if isDownloadRequired(remoteFilename, kind):
            error("Can't proceed without required %s download '%s'" % (kind, remoteFilename))
        else:
            global gMissingOptionalPackageNames
            if kind not in gMissingOptionalPackageNames:
                gMissingOptionalPackageNames[kind] = set()
            gMissingOptionalPackageNames[kind].add(remoteFilename)
            debug("Added %s to %s missing optional packages" % (remoteFilename, kind))
        
    return downloadSucceeded


def downloadResumableUrlIfNeeded(url, destPath, kind):
    debug("[rdownload?][%s] %s -> %s" % (kind, url, destPath))

    downloadSucceeded = False
    localHash = None
    remoteHash = None
    
    # maintain a global cache of everything downloaded since the program began
    if not destPath in gVerifiedDownloads:
        if os.path.isfile(destPath):
            # First compare local file size to remote file size
            remoteSize = remoteContentLength(url)
            localSize = os.path.getsize(destPath)
            debug("localSize = %i, remoteSize = %s" % (localSize, remoteSize))
            # If the mirror doesn't have the file, the download attempt reports it
            # as a missing optional or required file
            if remoteSize is None:
                downloadSucceeded = downloadResumableUrl(url, destPath, kind)
            # If local file is smaller, resume download
            elif localSize < remoteSize:
                print("resuming download (%s -> %s) at %i of %i bytes" % (url, destPath, localSize, remoteSize))
                downloadSucceeded = downloadResumableUrl(url, destPath, kind)
            # If local file is larger, automatically do a full redownload
            elif localSize > remoteSize:
                print("local download (%s -> %s) too large (%s bytes; %s expected); redownloading" % (url, destPath, localSize, remoteSize))
                os.remove(destPath)
                downloadSucceeded = downloadResumableUrl(url, destPath, kind)
            else:
                # complete file already exists - nothing to do
                debug("%s already exists; %s bytes" % (destPath, localSize))
                downloadSucceeded = True
        else:
            downloadSucceeded = downloadResumableUrl(url, destPath, kind)

        if downloadSucceeded:
            # Compare SHA256 hashes in all cases in case server file changed
            sha256FilePath = os.path.join(os.path.dirname(destPath), HASH_FILENAME)
            if not os.path.isfile(sha256FilePath):
                error("no directory hash file found at %s" % sha256FilePath)
            remoteFilename = os.path.basename(urllib.parse.urlsplit(url).path)
            remoteHash = lookupFilenameInSHA256DirectoryTable(sha256FilePath, remoteFilename)
            assert remoteHash is not None, "Can't find '%s' in '%s'" % (remoteFilename, sha256FilePath)

            localHash = sha256(destPath)
            assert localHash is not None, "Can't compute hash for '%s'" % destPath
            debug("lhash/rhash: %s / %s" % (localHash, remoteHash))
    
            # If hash mismatch, try full download one more time
            if localHash != remoteHash:
                print("Hash mismatch! %s (%s) != %s (%s)" % (url, remoteHash, destPath, localHash))
                os.remove(destPath)
                localHash = None
                downloadSucceeded = downloadResumableUrl(url, destPath, kind)
                if downloadSucceeded:
                    localHash = sha256(destPath)
                    if localHash != remoteHash:
                        error("SHA256 hashes do not match after redownload! %s (%s) != %s (%s)" % (url, remoteHash, destPath, localHash))
        
            if downloadSucceeded and localHash is not None and remoteHash is not None and localHash == remoteHash:
                print("Hash verified: %s" % localHash)
                gVerifiedDownloads.add(destPath)
            else:
                downloadSucceeded = False
    else:
        debug("-> %s already downloaded; skipping" % destPath)
        downloadSucceeded = True

    return downloadSucceeded
        
    
def downloadImagesForHost(hostdef):
    boardName = hostdef[HOSTMAP_FIELD_BOARD]
    openBSDVersionString = openBSDVersion(hostdef)
    
    # Create download directories
    outputDirs = prepareDownloadDirectories(hostdef, configValue(CONFIG_KEY_BUILD_ROOT_PATH))
    debug("Download directories: %r" % outputDirs)
    
    # Determine URL for downloading install sets based on OpenBSD version and architecture
    setsUrl = urlForHostInstallSets(hostdef)
    archSetsUrl = urljoin(setsUrl, sysArchNameForBoard(boardName) + '/')
    debug("archSetsUrl = %s" % archSetsUrl)

    print("Downloading install sets from %s..." % archSetsUrl)
    
    # Always download the latest SHA256 and BUILDINFO files for the system install sets
    print("Getting system SHA256 hashes...")
    hashUrl = urljoin(archSetsUrl, HASH_FILENAME)
    downloadUrl(hashUrl, os.path.join(outputDirs['system'], HASH_FILENAME))
    hashSigUrl = urljoin(archSetsUrl, HASH_SIGNED_FILENAME)
    downloadUrl(hashSigUrl, os.path.join(outputDirs['system'], HASH_SIGNED_FILENAME))
    buildInfoUrl = urljoin(archSetsUrl, BUILDINFO_FILENAME)
    downloadUrl(buildInfoUrl, os.path.join(outputDirs['system'], BUILDINFO_FILENAME))

    # Download install image
    installImageName = INSTALL_IMAGE_BASENAME + installImageNameInfixForBoard(boardName) + openBSDVersionString + INSTALL_IMAGE_EXTENSION
    print("Downloading '%s'..." % installImageName)
    installImageUrl = urljoin(archSetsUrl, installImageName)
    downloadResumableUrlIfNeeded(installImageUrl, os.path.join(outputDirs['system'], installImageName), 'install_system')

    # Resolve and download bootloader package(s), if the board needs any.
    # Package SHA256 listings land in <flavor>/packages/<arch>/, which may be a
    # different architecture directory than the board's own package arch.
    packagesRootDirPath = os.path.dirname(outputDirs['package'])
    bootloaderPackagesInfo = resolveBootloaderPackagesForHost(hostdef, setsUrl, packagesRootDirPath)
    for pkgLabel, pkgInfo in bootloaderPackagesInfo.items():
        print("Downloading '%s'..." % pkgInfo['filename'])
        downloadResumableUrlIfNeeded(pkgInfo['url'], os.path.join(pkgInfo['downloadDir'], pkgInfo['filename']), 'install_package')

    outputDirs['installImageName'] = installImageName
    
    # Download fileset packages
    print("Getting fileset packages...")
    setPackageFilenames = list()
    for setPackagePattern in SET_PACKAGE_NAMES:
        setPackageFilename = setPackagePattern.replace('%VERSION', openBSDVersionString)
        setPackageFilenames.append(setPackageFilename)
        print("Downloading '%s'..." % setPackageFilename)
        setPackageUrl = urljoin(archSetsUrl, setPackageFilename)
        downloadResumableUrlIfNeeded(setPackageUrl, os.path.join(outputDirs['system'], setPackageFilename), 'sets_package')
    
    outputDirs['setPackageFilenames'] = setPackageFilenames

    return outputDirs


def extractFilesFromTarIntoFlatDirectory(tarPath, memberPaths, destDir):
    with tempfile.TemporaryDirectory() as tmpDirName:
        tmpDirPath = Path(tmpDirName)
        with tarfile.open(tarPath, "r:*") as tar:
            for memberPath in memberPaths:
                extractedPath = os.path.join(destDir, os.path.basename(memberPath))
                tmpFilePath = os.path.join(tmpDirPath, memberPath) # The file is extracted as full path, not a top-level file, so extract in a temporary directory and then move the file up manually
                debug("Extract tar path %s -> %s -> %s" % (memberPath, tmpFilePath, extractedPath))
                try:
                    member = tar.getmember(memberPath)
                except KeyError:
                    error("'%s' does not contain '%s'. The package layout may have changed for this OpenBSD release; check the board's %s in %s, and its board/<BOARDNAME>/%s if it has one." % (tarPath, memberPath, BOARDMAP_FIELD_BOOTLOADER_BOARDNAME, BOARDMAP_FILENAME, BOOTLOADER_FILENAME))
                # Only a regular file is staged: a link, directory or special file in the package is refused
                if not member.isreg():
                    error("'%s' in '%s' is not a regular file" % (memberPath, tarPath))
                try:
                    tar.extract(member, path=tmpDirPath, set_attrs=False, filter='data')
                except TypeError: # Python without the tarfile extraction filters (< 3.12 / older patch releases)
                    tar.extract(member, path=tmpDirPath, set_attrs=False)
                shutil.move(tmpFilePath, extractedPath)

    
def manifestFileInfo(filename, path, boardnameForImageFlashing = None, defaultDdOptions = None):
    abspath = os.path.abspath(path)
    assert not containsWhitespace(filename)
    assert not containsWhitespace(abspath)
    assert os.path.isabs(abspath)
    imageInfo = {
        'filename': filename,
        'abspath': abspath
    }

    # Built-in defaults (e.g. Rockchip bootloader offsets) apply unless the
    # board's _FLASHOPTIONS.json has an entry for this file.
    if defaultDdOptions:
        imageInfo['ddOptions'] = dict(defaultDdOptions)

    if boardnameForImageFlashing is not None:
        flashOptionsForAllImages = installImageFlashOptionsForBoard(boardnameForImageFlashing)
        debug("Board '%s' flash options: %r" % (boardnameForImageFlashing, flashOptionsForAllImages))
        if flashOptionsForAllImages is not None:
            if filename in flashOptionsForAllImages:
                imageInfo['ddOptions'] = flashOptionsForAllImages[filename]['ddOptions']
                # The entry replaces the built-in options as a whole, offset included
                if 'seek' in (defaultDdOptions or dict()) and 'seek' not in (imageInfo['ddOptions'] or dict()):
                    warn("'%s' for board '%s' has no 'seek' in its %s entry, which replaces the built-in dd options (seek=%s), so it will be written to the start of the card" % (filename, boardnameForImageFlashing, FLASHOPTIONS_FILENAME, defaultDdOptions['seek']))

    return imageInfo


def stageImagesForHost(hostdef, downloadDirPaths):
    print("Staging install & set disks...")

    installerDiskManifest = list()
    setsDiskManifest = list()
    
    hostName = hostdef[HOSTMAP_FIELD_HOSTNAME]
    boardName = hostdef[HOSTMAP_FIELD_BOARD]
    
    # Create staging directories
    outputDirs = prepareStagingDirectories(hostdef, configValue(CONFIG_KEY_BUILD_ROOT_PATH))
    debug("Staging directories: %r" % outputDirs)

    #
    # BOOT/INSTALLER DISK
    #
    
    # Copy install image
    print("Copying install image (if needed)...")
    imageName = downloadDirPaths['installImageName']
    installImageSrcPath = os.path.join(downloadDirPaths['system'], imageName)
    installImageDstPath = os.path.join(outputDirs['install'], imageName)
    copyFileIfNeeded(installImageSrcPath, installImageDstPath)
    installerDiskManifest.append(manifestFileInfo(imageName, installImageDstPath, boardName))

    # Extract bootloader package(s), if any
    bootloaderPackagesInfo = bootloaderPackagesInfoForHost(hostdef)
    for pkgName, pkgInfo in bootloaderPackagesInfo.items():
        print("Staging '%s' (%s)..." % (pkgName, pkgInfo['filename']))
        debug("pkgInfo = %r" % pkgInfo)
        pkgPath = os.path.join(pkgInfo['downloadDir'], pkgInfo['filename'])
        debug("stage file path = %s" % pkgPath)
        tarBoardName = bootloaderBoardNameForBoard(boardName)
        tarMemberPaths = list()
        for imageName, imageOptions in pkgInfo['files'].items():
            tarMemberPath = os.path.join(UBOOT_TAR_BOARD_PARENT_PATH, tarBoardName, imageName)
            tarMemberPaths.append(tarMemberPath)
            installerDiskManifest.append(manifestFileInfo(imageName, os.path.join(outputDirs['install'], imageName), boardName, (imageOptions or dict()).get('ddOptions')))
        extractFilesFromTarIntoFlatDirectory(pkgPath, tarMemberPaths, outputDirs['install'])

    #
    # FILESETS DISK
    #
    print("Copying sets...")
    hashFileNames = [ HASH_FILENAME, HASH_SIGNED_FILENAME ]
    additionalTopLevelFilenames = [ BUILDINFO_FILENAME ]
    for setPackageFilename in downloadDirPaths['setPackageFilenames'] + hashFileNames + additionalTopLevelFilenames:
        global gMissingOptionalPackageNames
        if 'sets_package' in gMissingOptionalPackageNames and setPackageFilename in gMissingOptionalPackageNames['sets_package']:
            debug("Skipping missing optional 'sets_package' file '%s'" % setPackageFilename)
            continue
        print("Staging '%s'..." % setPackageFilename)
        setPackageFileSrcPath = os.path.join(downloadDirPaths['system'], setPackageFilename)
        setPackageFileDstPath = os.path.join(outputDirs['sets'], setPackageFilename)
        copyFileIfNeeded(setPackageFileSrcPath, setPackageFileDstPath)
        setsDiskManifest.append(manifestFileInfo(setPackageFilename, setPackageFileDstPath))
    
    # Generate and copy the site.tgz file
    sitePackagePath = generateSitePackage(hostName)
    sitePackageName = os.path.basename(sitePackagePath)
    print("Staging '%s'..." % sitePackageName)
    setPackageFileDstPath = os.path.join(outputDirs['sets'], sitePackageName)
    copyFileIfNeeded(sitePackagePath, setPackageFileDstPath)
    setsDiskManifest.append(manifestFileInfo(sitePackageName, setPackageFileDstPath))
    
    # Generate index.txt by running 'ls -l' so that it includes our site.tgz file to be picked up by autoinstall    
    print("Generating set package directory listing...")
    setPackageDirPath = outputDirs['sets']
    cmdResult = subprocess.run(["ls", "-l", os.path.abspath(setPackageDirPath)], capture_output = True, encoding="utf-8", check = True)
    setPackageDirListing = cmdResult.stdout
    setPackageDirListingPath = os.path.join(setPackageDirPath, SET_PACKAGE_DIR_LISTING_FILENAME)
    with open(setPackageDirListingPath, 'w') as dirListingFile:
        dirListingFile.write(setPackageDirListing)
    setsDiskManifest.append(manifestFileInfo(SET_PACKAGE_DIR_LISTING_FILENAME, setPackageDirListingPath))
    
    # Add any (available) files needed for autoinstall
    print("Adding autoinstall files...")
    for root, dirs, files in os.walk(autoinstallConfigurationRootPathForHost(hostdef)):
        for file in files:
            src = os.path.join(root, file)
            filename = os.path.basename(src)
            dst = os.path.join(outputDirs['sets'], filename)
            copyFileIfNeeded(src, dst)
            setsDiskManifest.append(manifestFileInfo(filename, dst))

    return {
        'installer_disk': installerDiskManifest,
        'sets_disk': setsDiskManifest
    }
    

def generateMasteringImageForHostname(hostname):
    # Clear any globals that may have gotten reused
    global gMissingOptionalPackageNames
    gMissingOptionalPackageNames = dict()

    print("Begin mastering image for host '%s'..." % hostname)
    # Load host definition
    hostdef = getHostDefinition(hostname)
    if hostdef is None:
        error("No host found with name '%s'" % hostname)
    printHostConfigurationForDefinition(hostdef)

    downloadDirs = downloadImagesForHost(hostdef)
    
    diskManifests = stageImagesForHost(hostdef, downloadDirs)

    print("Finished mastering image for host '%s'." % hostname)
    
    debug("diskManifests = %r" % diskManifests)
    
    return diskManifests


def main(argv):
    global PROGRAM_DESCRIPTION
    argParser = OortArgs(PROGRAM_DESCRIPTION)
    argParser.addArg("hostnames", nargs='*', help="Name(s) of host(s) for which to generate mastering images")
    args = OortInit(argParser)

    hostnames = args.hostnames

    completedCount = 0

    if hostnames == None or len(hostnames) == 0:
        hostnames = list()
        for hostdef in OortCommon.gHostMap:
            if not hostdef[HOSTMAP_FIELD_ROLE] == HOST_ROLE_VIRTUAL: # skip virtual entries
                hostnames.append(hostdef[HOSTMAP_FIELD_HOSTNAME])

    debug("Hosts enqueued: %r" % hostnames)
    
    for hostname in hostnames:
        generateMasteringImageForHostname(hostname)
        completedCount += 1
    
    print("%i mastering image%s generated." % (completedCount, "" if completedCount == 1 else "s"))
	

if __name__ == "__main__":
    main(sys.argv[1:])
