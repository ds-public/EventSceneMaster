"""ソフトウェアの名称や版などの情報。直下の SoftwareInfo.json で管理する。"""

from pathlib import Path
from typing import NamedTuple

from .script import read_json

INFORMATION = Path(__file__).resolve().parents[1] / "SoftwareInfo.json"


class Software(NamedTuple):
    name: str
    author: str
    version: str
    copyright: str
    license: str
    # [(表示名, ライセンス文のファイル)]
    license_files: list
    manual: Path
    release_note: Path


def load_software(path=None):
    """情報を読む。読めない場合と、項目が欠けている場合は ValueError とする。"""
    path = path or INFORMATION
    try:
        data = read_json(path.read_bytes())
        texts = [data[key] for key in ("name", "author", "version", "copyright", "license")]
        files = [(item["label"], item["file"]) for item in data["license_files"]]
        pages = [data[key] for key in ("manual", "release_note")]
        if not all(isinstance(item, str) for item in (*texts, *pages, *sum(files, ()))):
            raise TypeError("文字列ではない項目があります")
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise ValueError(f"{path.name} を読み込めません: {error}") from error
    return Software(*texts, [(label, path.parent / file) for label, file in files], *(path.parent / page for page in pages))


def version():
    """版だけを読む。情報のファイルが壊れていても、作業は続けられるようにする。"""
    try:
        return load_software().version
    except ValueError:
        return "不明"
