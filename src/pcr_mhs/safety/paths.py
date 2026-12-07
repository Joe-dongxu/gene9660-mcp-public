"""Keep data tools within their configured evidence and output directories."""
from pathlib import Path


def readable_path(path: str | Path, roots: list[Path], suffixes: set[str] | None = None) -> Path:
    target = Path(path).expanduser().resolve()
    if not any(target.is_relative_to(root.resolve()) for root in roots):
        raise ValueError("Input is outside the configured data roots")
    if not target.is_file():
        raise FileNotFoundError(str(target))
    if suffixes and target.suffix.lower() not in suffixes:
        raise ValueError("Unsupported input file type")
    return target


def new_output(directory: Path, filename: str) -> Path:
    if not filename or Path(filename).name != filename or "/" in filename or "\\" in filename:
        raise ValueError("Output must be a filename, not a path")
    directory = directory.resolve()
    directory.mkdir(parents=True, exist_ok=True)
    target = (directory / filename).resolve()
    if not target.is_relative_to(directory) or target.exists():
        raise ValueError("Output already exists or is outside the export directory")
    return target
