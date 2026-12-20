# SPDX-License-Identifier: GPL-2.0-only
"""Prepare or verify the local source candidate from the reviewed inclusion list."""

import argparse
import gzip
import io
import os
import stat
import subprocess
import tarfile
from hashlib import sha256
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
LIST = ROOT / "tools/public-alpha-files.tsv"
DESTINATION = ROOT / "work/public-alpha"
PRIVATE = {".git", ".aws", ".ssh", ".npmrc", ".mcp.json", "client-data", ".codex",
           ".serena", ".agents", "__pycache__", "project-handoff", ".venv",
           ".cache", ".ruff_cache", ".pytest_cache", "htmlcov", "outputs"}
ASSETS = b"work/sb-ui-kit-v19.5/kit/assets"


def relative_path(value):
    path = Path(value)
    if (path.is_absolute() or not path.parts or ".." in path.parts
            or path.as_posix() != value or any(ord(char) < 32 or ord(char) == 127 for char in value)
            or path.parts[:2] == ("doc", "releves")
            or any(part in PRIVATE or part == ".env" or part.startswith((".env.", "library-read-"))
                   for part in path.parts)):
        raise ValueError("Chemin interdit dans la liste d’inclusion")
    return path


def source_file(path):
    current = ROOT
    for part in path.parts:
        current /= part
        if current.is_symlink():
            raise ValueError(f"Lien symbolique interdit pour {path}")
    if not current.is_file():
        raise ValueError(f"Source régulière manquante pour {path}")
    return current


def payload():
    files = {}
    targets = []
    for line in source_file(LIST.relative_to(ROOT)).read_text().splitlines():
        if not line or line.startswith("#"):
            continue
        source, target = map(relative_path, line.split("\t"))
        forbidden_suffixes = {".pdf", ".html", ".deb", ".zip", ".7z", ".log", ".so", ".mo", ".pyc",
                              ".pem", ".key", ".p12", ".pfx", ".kdbx", ".sqlite", ".sqlite3", ".db",
                              ".tar", ".gz", ".xz", ".bz2", ".tgz", ".rar"}
        if (target in files or target.name == "SHA256SUMS"
                or any(path.suffix.lower() in forbidden_suffixes for path in (source, target))
                or target.name.lower() in ("firefox.png", "plex.png") or target.name.startswith("game-")):
            raise ValueError(f"Destination interdite ou répétée : {target}")
        readmes = {Path("tools/public-alpha-readme.md"): Path("README.md"),
                   Path("tools/public-alpha-readme.fr.md"): Path("README.fr.md")}
        artwork = (source.parent.as_posix() == ASSETS.decode()
                   and target == Path("assets/runtime") / source.name
                   and source.name in ("ae7.webp", "ae9.webp", "zxr.webp", "conn-ae7.webp",
                                       "conn-ae9.webp", "conn-zxr.webp"))
        if ((source != target and readmes.get(source) != target and not artwork)
                or source.parts[0] == "work" and not artwork or target.parts[0] == "work"):
            raise ValueError(f"Mapping public interdit : {target}")
        targets.append(target)
        source = source_file(source)
        data = source.read_bytes()
        if target.as_posix() in ("python/overview.py", "data/resources.xml"):
            if ASSETS not in data and b"assets/runtime" not in data:
                raise ValueError(f"Chemin de ressources à revoir dans {target}")
            data = data.replace(ASSETS, b"assets/runtime")
        files[target] = data, 0o755 if source.stat().st_mode & 0o111 else 0o644
    # The distributed list is self-contained and uses the public paths.
    manifest = LIST.relative_to(ROOT)
    if manifest not in files:
        raise ValueError("Liste publique absente du candidat")
    files[manifest] = ("# Source publique<TAB>destination\n" +
                       "".join(f"{p}\t{p}\n" for p in sorted(targets))).encode(), 0o644
    checksums = "".join(f"{sha256(data).hexdigest()}  {path.as_posix()}\n"
                        for path, (data, _) in sorted(files.items()))
    files[Path("SHA256SUMS")] = checksums.encode(), 0o644
    return files


def prepare(files, destination):
    destination.mkdir(parents=False)
    for path, (data, mode) in files.items():
        target = destination / path
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as stream:
            stream.write(data)
        target.chmod(mode)


def verify(files, destination, *, git_checkout=False):
    if destination.is_symlink() or not destination.is_dir():
        raise ValueError("Candidat absent ou lié")
    actual = set()
    parents = {parent for path in files for parent in path.parents}
    pending = list(destination.iterdir())
    while pending:
        path = pending.pop()
        if git_checkout and path == destination / ".git":
            continue
        relative = relative_path(path.relative_to(destination).as_posix())
        if path.is_symlink() or not (path.is_dir() or path.is_file()):
            raise ValueError(f"Entrée non régulière : {relative}")
        if path.is_file():
            actual.add(relative)
        elif relative not in parents:
            raise ValueError(f"Répertoire étranger : {relative}")
        else:
            pending.extend(path.iterdir())
    if actual != files.keys():
        raise ValueError(f"Liste différente ({len(actual - files.keys())} en trop, "
                         f"{len(files.keys() - actual)} manquants)")
    for relative, (data, mode) in files.items():
        path = destination / relative
        if path.read_bytes() != data or stat.S_IMODE(path.stat().st_mode) != mode:
            raise ValueError(f"Contenu ou mode différent : {relative}")


def verify_public_source(files):
    """Check a clean public checkout or extracted archive before compilation."""
    expected = dict(files)
    checksum = ROOT / "SHA256SUMS"
    if not checksum.exists() and not checksum.is_symlink():
        expected.pop(Path("SHA256SUMS"))
    verify(expected, ROOT, git_checkout=True)


def verify_tracked(files):
    """Require the reviewed public tree at HEAD before generating a CI archive."""
    raw = subprocess.check_output(["git", "--no-optional-locks", "ls-tree", "-r", "-z", "HEAD"], cwd=ROOT)
    tracked = {}
    for entry in raw.split(b"\0"):
        if entry:
            meta, name = entry.split(b"\t", 1)
            mode, kind, _ = meta.split()
            if kind != b"blob" or mode not in (b"100644", b"100755"):
                raise ValueError("Entrée Git non régulière")
            tracked[relative_path(name.decode())] = int(mode[-3:], 8)
    expected = files.keys() - {Path("SHA256SUMS")}
    if tracked.keys() - {Path("SHA256SUMS")} != expected:
        raise ValueError("HEAD diverge de la liste publique autorisée")
    subprocess.run(["git", "--no-optional-locks", "diff", "--quiet", "HEAD", "--"], cwd=ROOT, check=True)
    for path, mode in tracked.items():
        data, public_mode = files[path]
        if mode != public_mode or source_file(path).read_bytes() != data:
            raise ValueError(f"HEAD doit contenir la forme publique normalisée : {path}")
    verify({path: files[path] for path in tracked}, ROOT, git_checkout=True)


def archive(files, output):
    epoch = int(os.environ.get("SOURCE_DATE_EPOCH", "1767225600"))
    with output.open("xb") as stream, gzip.GzipFile(filename="", mode="wb", fileobj=stream, mtime=epoch) as zipped:
        with tarfile.open(fileobj=zipped, mode="w", format=tarfile.USTAR_FORMAT) as tar:
            for path, (data, mode) in sorted(files.items()):
                entry = tarfile.TarInfo(path.as_posix())
                entry.size, entry.mode, entry.mtime = len(data), mode, epoch
                tar.addfile(entry, io.BytesIO(data))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    operation = parser.add_mutually_exclusive_group()
    operation.add_argument("--verify", action="store_true", help="compare the candidate with the inclusion list")
    parser.add_argument("--destination", type=Path, default=DESTINATION)
    operation.add_argument("--archive", type=Path, help="write a new reproducible source tar.gz")
    operation.add_argument("--check-public", action="store_true", help="check the public source tree without writing")
    parser.add_argument("--tracked", action="store_true", help="require an exact public Git HEAD")
    args = parser.parse_args()
    try:
        files = payload()
        if args.tracked:
            verify_tracked(files)
        if args.check_public:
            verify_public_source(files)
        elif args.archive:
            archive(files, args.archive)
        else:
            destination = args.destination.absolute()
            if destination.resolve() != destination:
                raise ValueError("Destination avec lien symbolique")
            if not args.verify:
                prepare(files, destination)
            verify(files, destination)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{error}\n")
    print(f"{len(files)} fichiers · liste, modes et contenu vérifiés")


if __name__ == "__main__":
    main()
