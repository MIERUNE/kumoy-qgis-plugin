"""添付画像のローカルキャッシュ。

添付は immutable（差し替えは別の ID になる）なので、ローカルに在ればそれを使う
だけでよく、期限も差分同期も要らない。

ベクタのキャッシュディレクトリの下に置く。ブラウザの「ベクタのキャッシュを削除」
と容量表示（どちらもディレクトリを再帰的に見る）にそのまま含まれる。
"""

import os
import re

from qgis.core import QgsApplication

# 添付カラムの属性値: {attachmentId}.{ext}
_VALUE_PATTERN = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.(jpg|png|webp)"
)


def _get_cache_dir() -> str:
    cache_dir = os.path.join(
        QgsApplication.qgisSettingsDirPath(),
        "kumoygis",
        "local_cache",
        "vectors",
        "attachments",
    )
    os.makedirs(cache_dir, exist_ok=True)
    return cache_dir


def get_cache_path(value: str) -> str:
    """属性値に対応するキャッシュファイルのパスを返す（存在は問わない）。

    Raises:
        ValueError: 添付の値でない場合。属性値はそのままファイル名になるので、
            ``../`` などを含む任意の文字列をパスに使わないよう形式で弾く。
    """
    if not _VALUE_PATTERN.fullmatch(value):
        raise ValueError(f"Not a Kumoy attachment: {value}")

    return os.path.join(_get_cache_dir(), value)
