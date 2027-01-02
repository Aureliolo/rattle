# Copyright 2026 Anthropic PBC
# SPDX-License-Identifier: Apache-2.0

"""The package extension, which makes build files for packages of crates that bring none.

A package is a folder with a `Rattle.json` and its crates' sources, and nothing in it runs when Bazel reads it. Each of
its crates becomes a `rattle_library` as in this module, so it is proved like one. See rfcs/0000-packages.md.

A package may require another by name, version and `from`. The program's `packages` has to list it, and only then may the
package's crates depend on its crates.

A package comes from a `path` (a folder), or from a `url` (a zip archive) and its `sha256`. The archive is unpacked only
after the checksum matches, and then is read like a folder. It is a zip, since the tar reader of Bazel 9.3.1 makes hard links
to files outside of it. And only the entries below one folder are taken, since both readers write outside of it for a name
with `..`.
"""

_MANIFEST = "Rattle.json"
_FOLDERS = ["lemmas", "proofs", "specs", "src"]
_SOURCES = (".antt", ".rs", ".rt")
# In lowercase, since a disk that ignores case finds BUILD.bazel as build.bazel.
_BUILD_FILES = ["build", "build.bazel", "module.bazel", "repo.bazel", "workspace", "workspace.bazel"]

# Starlark has no `while`, so a walk through a crate's folders needs a limit.
_MOST_FOLDERS = 10000

# The largest number that a setting takes. Bazel's own limit is at 32 bits.
_MOST = 1 << 20

# The largest archive, in bytes. A package is source code.
_MOST_BYTES = 32 << 20

# The longest package address, in characters (rfcs/0000-packages.md).
_MOST_ADDRESS = 200

# Where a fetched archive goes. A crate can't have this name, which has a dash. REPO.bazel keeps Bazel from loading
# a BUILD file in it, as the archive can have one anywhere outside of the crates' folders.
_ARCHIVE = "crate-archive"

# Where the archive of a required package is unpacked for a moment, to read which crates it has.
_OTHER = "crate-required"

_LETTERS = "abcdefghijklmnopqrstuvwxyz"
_DIGITS = "0123456789"
_HEX = "0123456789abcdef"

# Windows opens these as devices, not files, in any folder.
_DEVICES = ["con", "prn", "aux", "nul"] + ["com%d" % n for n in range(10)] + ["lpt%d" % n for n in range(10)]

# The seven crates that come with `std`, reserved from packages (issue #706).
# Optional library crates (`arena`, `bump`, `gpu`, `half`) stay free to use.
_STD_CRATES = ["access", "alloc", "core", "global", "heap", "os", "std"]

# What a crate may set, with the type of each. `rattle_library` describes them.
_SETTINGS = {
    "axioms": "list",
    "const_eval": "bool",
    "deps": "list",
    "large": "bool",
    "proof_megabytes": "int",
    "sliced": "bool",
    "test_deps": "list",
    "threads": "int",
    "unproved": "list",
    "unproved_tests": "list",
}

_BUILD = """load("{rules}", "rattle_library")

rattle_library(
{attributes}
)
"""

def _check_keys(what, value, required, optional = []):
    if type(value) != "dict":
        fail("%s has to be an object, not %s" % (what, value))
    for key in value:
        if key not in required and key not in optional:
            fail("%s has an unknown key `%s`" % (what, key))
    for key in required:
        if key not in value:
            fail("%s needs `%s`" % (what, key))

def _check_version(what, version):
    parts = version.split(".") if type(version) == "string" else []
    if len(parts) != 3 or [it for it in parts if not it.isdigit() or it != str(int(it))]:
        fail("%s needs a version of three numbers, like \"0.1.0\", not %s" % (what, version))

def _consists_of(text, characters):
    return not [it for it in text.elems() if it not in characters]

def _check_source(what, package):
    """Where the package is from: a `path`, or a `url` with its `sha256`, and one of the two."""
    if "path" in package and "url" in package:
        fail("%s has a `path` and a `url`, and needs one of them" % what)
    if "path" not in package and "url" not in package:
        fail("%s needs a `path` or a `url`" % what)
    if "path" in package:
        if "sha256" in package:
            fail("%s has a `sha256`, which goes with a `url` and not with a `path`" % what)
        _quoted("`path` of %s" % what, package["path"])
        return
    _quoted("`url` of %s" % what, package["url"])
    if not package["url"].startswith(("https://", "file:///")):
        fail("the `url` of %s has to start with https:// (or file:/// for a file), not %s" % (what, package["url"]))
    if "sha256" not in package:
        fail("%s needs a `sha256`, with its `url`" % what)
    sha256 = package["sha256"]
    if type(sha256) != "string" or len(sha256) != 64 or not _consists_of(sha256, _HEX):
        fail("the `sha256` of %s has to be 64 lowercase hex digits, not %s" % (what, repr(sha256)))

def _check_from(what, address):
    """The package's project address: a lowercase host name and path (rfcs/0000-packages.md)."""
    where = "`from` of %s" % what
    if type(address) != "string" or not address:
        fail("%s has to be a non-empty package address, not %s" % (where, repr(address)))
    if len(address) > _MOST_ADDRESS:
        fail("%s has %d characters, and an address can have at most %d" % (where, len(address), _MOST_ADDRESS))
    if "://" in address or address.lower().startswith(("http:", "https:")):
        fail("%s cannot include a protocol like `https://`: %s" % (where, repr(address)))
    if "/" not in address:
        fail("%s has to be a lowercase host name followed by `/` and a path, not %s" % (where, repr(address)))
    host, path = address.split("/", 1)
    if ":" in host:
        fail("%s cannot include a port in its host: %s" % (where, repr(address)))
    if not _consists_of(host, _LETTERS + _DIGITS + ".-"):
        fail("%s has a host with characters other than lowercase letters, digits, `.` and `-`: %s" % (where, repr(address)))
    labels = host.split(".")
    if len(labels) < 2 or [it for it in labels if not it or len(it) > 63 or it[0] == "-" or it[-1] == "-"]:
        fail("%s has a host that is not a domain name with a dot in it: %s" % (where, repr(address)))
    if labels[-1][:1] not in _LETTERS.elems():
        fail("%s has a host that looks like an IP address: %s" % (where, repr(address)))
    if path.endswith("/"):
        fail("%s has a path that ends in `/`: %s" % (where, repr(address)))
    for part in path.split("/"):
        if not part or part in [".", ".."]:
            fail("%s has a path with an empty, `.` or `..` part: %s" % (where, repr(address)))
        if not _consists_of(part, _LETTERS + _DIGITS + "-._~"):
            fail("%s has a path with characters other than lowercase letters, digits, `-._~` and `/`: %s" % (where, repr(address)))
        if part.endswith(".git"):
            fail("%s has a path part that ends in `.git`: %s" % (where, repr(address)))

def _library(ctx):
    """The names of our own library's crates."""
    folder = ctx.path(Label("//library/std:BUILD.bazel")).dirname.dirname
    return [it.basename for it in folder.readdir() if it.get_child("BUILD.bazel").exists]

def _read(ctx, file):
    manifest = json.decode(ctx.read(file), default = None)
    if manifest == None:
        fail("%s is not valid JSON" % file)
    return manifest

def _child(folder, name):
    """What `folder` has under this name. It can't be a link, which could lead out of the package."""
    child = folder.get_child(name)
    if not child.exists:
        fail("%s is missing, or is a symbolic link to nothing" % child)
    if str(child.realpath) != str(folder.realpath.get_child(name)):
        fail("%s is a symbolic link, which a package can't have" % child)
    return child

def _crate_folder(what, package, path):
    parts = path.split("/") if type(path) == "string" else [""]
    if parts == ["."]:
        return package
    if [it for it in parts if it in ["", ".", ".."]]:
        fail("%s needs a `path` in its package, like \"http\" or \".\", not \"%s\"" % (what, path))
    folder = package
    for part in parts:
        folder = _child(folder, part)
    if not folder.is_dir:
        fail("%s has the `path` \"%s\", which is no folder" % (what, path))
    return folder

def _sources(crate):
    """The crate's source files, by their paths from its folder."""
    found = {}

    # `readdir` has Bazel watch what is in the folder, so that a new one of these is seen, and `exists` would not.
    folders = [(it.basename, _child(crate, it.basename)) for it in crate.readdir() if it.basename in _FOLDERS]
    for _ in range(_MOST_FOLDERS):
        if not folders:
            return found
        path, folder = folders.pop()
        for name in [it.basename for it in folder.readdir()]:
            file = _child(folder, name)
            if "=" in name:
                fail("%s has an `=` in its name. The compiler is given a file as NAME=PATH and can't tell which `=` ends the name: rename the file or the folder" % file)
            if name.lower() in _BUILD_FILES or name.endswith(".bzl"):
                fail("%s is a file for Bazel, which a package can't have" % file)
            if file.is_dir:
                folders.append((path + "/" + name, file))
            elif name.endswith(_SOURCES):
                found[path + "/" + name] = file
    fail("%s has more than %d folders" % (crate, _MOST_FOLDERS))

def _quoted(what, text):
    """The text as a string of a build file. It has nothing that could end that string."""
    if type(text) != "string" or [it for it in text.elems() if it < " " or it in "\"\\"]:
        fail("%s has to be text without quotes, backslashes and control characters, not %s" % (what, repr(text)))
    return '"%s"' % text

def _dep(what, name, crates, library, required):
    _quoted(what, name)
    if name in crates:
        return "//" + name
    if name in library:
        return str(Label("//library/" + name))
    found = required.get(name, [])
    if not found:
        fail("%s names `%s`, which is neither a crate of its package nor of Rattle's library, and no package in its `requires` has one of that name" % (what, name))
    if len(found) > 1:
        fail("%s names `%s`, which is a crate of %s, and a name has to mean one crate" % (what, name, " and of ".join([it[1] for it in found])))
    return found[0][0]

def _setting(what, key, value, crates, library, required):
    what = "`%s` of %s" % (key, what)
    if type(value) != _SETTINGS[key]:
        fail("%s has to be a%s, not %s" % (what, {"bool": " boolean", "int": " whole number", "list": " list"}[_SETTINGS[key]], repr(value)))
    if type(value) == "list":
        if key in ["deps", "test_deps"]:
            value = [_dep(what, it, crates, library, required) for it in value]
        return "[%s]" % ", ".join([_quoted(what, it) for it in value])
    if type(value) == "int" and (value < 1 or value > _MOST):
        fail("%s has to be from 1 to %d, not %d" % (what, _MOST, value))
    return str(value)

def _fetch(rctx, name, version, url, sha256, into):
    """The folder of a package that comes as an archive, which is unpacked after the checksum is right."""
    what = "the package `%s`" % name
    file = into + ".zip"
    got = rctx.download(url, file, sha256 = sha256, allow_fail = True)
    if not got.success:
        fail("%s could not be downloaded from %s with the sha256 %s: %s" % (what, url, sha256, got.error))
    if got.size_bytes > _MOST_BYTES:
        fail("the archive of %s has %d bytes, and a package can have %d" % (what, got.size_bytes, _MOST_BYTES))

    # Only the entries below this folder are taken. That is also what keeps one named `../x` from landing outside.
    rctx.extract(file, into, strip_prefix = "%s-%s" % (name, version), type = "zip")
    rctx.delete(file)
    return rctx.path(into)

def _local(rctx, path):
    return rctx.path(rctx.attr.program).dirname.get_child(path).realpath

def _manifest(rctx, name, package):
    """The manifest file of the package in the folder `package`, and what it says."""
    if not package.get_child(_MANIFEST).exists:
        fail("the package `%s` has no %s in %s" % (name, _MANIFEST, package))
    file = _child(package, _MANIFEST)
    return file, _read(rctx, file)

def _meets(have, want):
    """Whether version `have` is at least `want`, with its first number, or its first two if that is 0."""
    have = [int(it) for it in have.split(".")]
    want = [int(it) for it in want.split(".")]
    same = 1 if want[0] else 2
    return have >= want and have[:same] == want[:same]

def _other_manifest(rctx, name, package):
    """The manifest of another package of the program, read from where its `packages` has it."""
    if "url" in package:
        folder = _fetch(rctx, name, package["version"], package["url"], package["sha256"], _OTHER)
    else:
        folder = _local(rctx, package["path"])
    file, manifest = _manifest(rctx, name, folder)
    if "url" in package:
        rctx.delete(_OTHER)
    return file, manifest

def _crate_names(rctx, name, package):
    """The crates of a required package."""
    file, manifest = _other_manifest(rctx, name, package)
    if type(manifest) != "dict" or type(manifest.get("crates")) != "dict":
        fail("%s needs `crates`, an object" % file)
    return manifest["crates"].keys()

def _also_requires(rctx, packages, name, address):
    """A package that requires `name` from another address than `address`, with that address."""
    for other, package in packages.items():
        if other in [name, rctx.attr.package]:
            continue
        file, manifest = _other_manifest(rctx, other, package)
        requires = manifest.get("requires") if type(manifest) == "dict" else None
        want = requires.get(name) if type(requires) == "dict" else None
        if type(want) == "dict" and "from" in want:
            _check_from("`requires` of %s on `%s`" % (file, name), want["from"])
            if want["from"] != address:
                return other, want["from"]
    return None

def _required(rctx, file, requires):
    """The crates that `requires` of the manifest `file` allows, each with its label and what to call its package."""
    if type(requires) != "dict":
        fail("`requires` of %s has to be an object" % file)
    if not requires:
        return {}
    packages = _read(rctx, rctx.attr.program)["packages"]

    # The extension's repositories differ only in the names that it gave them. A canonical label can't be taken by
    # a module that the rattle module depends on, as `@NAME` would be.
    prefix = rctx.name.removesuffix(rctx.attr.package)
    crates = {}
    for name, want in requires.items():
        what = "`requires` of %s on `%s`" % (file, name)
        if type(want) != "dict":
            fail("%s has to be {\"version\": \"1.2.3\", \"from\": \"HOST/PATH\"}, not %s" % (what, repr(want)))
        _check_keys(what, want, ["from", "version"])
        _check_version(what, want["version"])
        _check_from(what, want["from"])
        if name == rctx.attr.package:
            fail("%s names the package itself" % what)
        entry = "\"%s\": {\"version\": \"%s\", \"from\": \"%s\"" % (name, want["version"], want["from"])
        if name not in packages:
            fail("%s needs it in `packages` of %s. Add %s} there, and in it its `url` and `sha256`, or its `path`" % (what, rctx.attr.program, entry))
        have = packages[name]
        if not _meets(have["version"], want["version"]):
            numbers = want["version"].split(".")
            below = "%d.0.0" % (int(numbers[0]) + 1) if int(numbers[0]) else "0.%d.0" % (int(numbers[1]) + 1)
            fail("%s asks for %s or later, below %s, and `packages` of %s has %s" % (what, want["version"], below, rctx.attr.program, have["version"]))
        if "from" not in have:
            fail("%s asks for it from %s. Add \"from\": \"%s\" to its entry in `packages` of %s" % (what, want["from"], want["from"], rctx.attr.program))
        if have["from"] != want["from"]:
            other = _also_requires(rctx, packages, name, want["from"])
            if other:
                fail("the package `%s` requires `%s` from %s, and the package `%s` requires it from %s. Those are two projects, and a program has one package of a name, so only their authors can change this" % (rctx.attr.package, name, want["from"], other[0], other[1]))
            fail("%s asks for it from %s, and `packages` of %s has it from %s, which is another project" % (what, want["from"], rctx.attr.program, have["from"]))
        for crate in _crate_names(rctx, name, have):
            crates.setdefault(crate, []).append(("@@%s%s//%s" % (prefix, name, crate), "the required package `%s`" % name))
    return crates

def _package_impl(rctx):
    if rctx.attr.url:
        package = _fetch(rctx, rctx.attr.package, rctx.attr.version, rctx.attr.url, rctx.attr.sha256, _ARCHIVE)
        rctx.file("REPO.bazel", 'ignore_directories(["%s"])\n' % _ARCHIVE)
    else:
        package = _local(rctx, rctx.attr.path)
    file, manifest = _manifest(rctx, rctx.attr.package, package)

    _check_keys(str(file), manifest, ["crates", "name", "version"], ["rattle", "requires"])
    for key, expected in {"name": rctx.attr.package, "version": rctx.attr.version}.items():
        if manifest[key] != expected:
            fail("%s has the %s %s, but %s asks for %s" % (file, key, manifest[key], rctx.attr.program, expected))
    _quoted("`rattle` of %s" % file, manifest.get("rattle", ""))

    crates, library = manifest["crates"], _library(rctx)
    if type(crates) != "dict" or not crates:
        fail("`crates` of %s has to be an object with at least one crate" % file)
    required = _required(rctx, file, manifest.get("requires", {}))
    crate_prefix = manifest["name"].replace("-", "_")
    for name, crate in crates.items():
        what = "the crate `%s` of %s" % (name, file)
        if name[:1] not in _LETTERS.elems() or not _consists_of(name, _LETTERS + _DIGITS + "_"):
            fail("%s needs a name of lowercase letters, digits and underscores that starts with a letter" % what)
        if name in _DEVICES:
            fail("%s has the name of a device of Windows" % what)
        if name in _STD_CRATES:
            fail("%s has the name of a crate in Rattle's standard library" % what)
        if "___" in name and name != crate_prefix:
            if not name.startswith(crate_prefix + "___"):
                fail("%s has to start with `%s` before `___`, followed by a crate name" % (what, crate_prefix))
            tail = name[len(crate_prefix) + 3:]
            if not tail or tail.startswith("_") or tail.endswith("_") or "__" in tail:
                fail("%s has to start with `%s` before `___`, followed by a crate name" % (what, crate_prefix))
        _check_keys(what, crate, ["path"], _SETTINGS.keys())

        for path, source in _sources(_crate_folder(what, package, crate["path"])).items():
            rctx.symlink(source, name + "/" + path)
        settings = {key: _setting(what, key, crate[key], crates, library, required) for key in sorted(crate) if key != "path"}
        lines = ["    %s = %s," % it for it in ({"name": _quoted(what, name)} | settings).items()]
        rctx.file(name + "/BUILD.bazel", _BUILD.format(attributes = "\n".join(lines), rules = Label(":rules.bzl")), executable = False)

_package = repository_rule(
    implementation = _package_impl,
    attrs = {
        "package": attr.string(doc = "Its name.", mandatory = True),
        "path": attr.string(doc = "Its folder, from that of the program's manifest."),
        "program": attr.label(doc = "The program's manifest.", mandatory = True),
        "sha256": attr.string(doc = "The checksum of its archive."),
        "url": attr.string(doc = "Where its archive is."),
        "version": attr.string(doc = "The version that the program asks for.", mandatory = True),
    },
)

def _crates_impl(mctx):
    files = []
    for module in mctx.modules:
        # Another module's choice of packages would be one more thing to trust.
        if module.tags.from_file and not module.is_root:
            fail("the module `%s` uses cargo rattle, but only the program's own module can" % module.name)
        files += [it.file for it in module.tags.from_file]
    if len(files) > 1:
        fail("a program has one %s, so use `crates.from_file` once" % _MANIFEST)

    for file in files:
        manifest = _read(mctx, file)
        _check_keys(str(file), manifest, ["packages"])
        if type(manifest["packages"]) != "dict":
            fail("`packages` of %s has to be an object" % file)
        seen = {}
        for name, package in manifest["packages"].items():
            what = "the package `%s` of %s" % (name, file)
            if name[:1] not in _LETTERS.elems() or not _consists_of(name, _LETTERS + _DIGITS + "_-"):
                fail("%s needs a name of lowercase letters, digits, underscores and dashes that starts with a letter" % what)
            if name in _DEVICES:
                fail("%s has the name of a device of Windows" % what)
            crate_name = name.replace("-", "_")
            if crate_name in _STD_CRATES:
                fail("%s has the name of a crate in Rattle's standard library" % what)
            if crate_name in seen:
                fail("%s and `%s` both normalize to the crate name `%s`" % (what, seen[crate_name], crate_name))
            seen[crate_name] = name
            _check_keys(what, package, ["version"], ["from", "path", "sha256", "url"])
            _check_version(what, package["version"])
            _check_source(what, package)
            if "from" in package:
                _check_from(what, package["from"])
            _package(name = name, package = name, program = file, version = package["version"], **{k: package[k] for k in ["path", "sha256", "url"] if k in package})

    # It depends on these files alone, so the lock file needs no copy of it.
    return mctx.extension_metadata(reproducible = True)

crates = module_extension(
    doc = "Makes a repository of each package that a program's Rattle.json lists, with its crates at `@PACKAGE//CRATE`.",
    implementation = _crates_impl,
    tag_classes = {
        "from_file": tag_class(attrs = {"file": attr.label(doc = "The program's Rattle.json.", mandatory = True)}),
    },
)
