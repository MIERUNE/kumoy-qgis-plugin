"""Vector の地物に添付する画像（kumoy-services の docs/attachment-adr.md）。"""

from dataclasses import dataclass

from .client import ApiClient


@dataclass
class AttachmentUpload:
    """``POST /_qgis/vector/{id}/attachment`` のレスポンス。

    ``value`` を添付カラムの属性値として書き込むと、添付が地物に付く。それまでは
    どの地物にも属さない。URL はどちらも署名済みの絶対 URL で、申告したサイズと
    異なるボディは S3 が拒否する。
    """

    value: str
    upload_url: str
    content_type: str
    thumbnail_upload_url: str
    thumbnail_content_type: str


def create_attachment(
    vector_id: str, column: str, ext: str, bytes: int, thumbnail_bytes: int
) -> AttachmentUpload:
    """添付を発行し、原本とサムネイルのアップロード先を取得する。

    Raises:
        QuotaExceededError: ストレージの上限超過時（429）。
        ValidateError: ``column`` が添付カラムでない場合（422）。
    """
    response = ApiClient.post(
        f"/_qgis/vector/{vector_id}/attachment",
        {
            "column": column,
            "ext": ext,
            "bytes": bytes,
            "thumbnailBytes": thumbnail_bytes,
        },
    )
    return AttachmentUpload(
        value=response["value"],
        upload_url=response["uploadUrl"],
        content_type=response["contentType"],
        thumbnail_upload_url=response["thumbnailUploadUrl"],
        thumbnail_content_type=response["thumbnailContentType"],
    )


def get_attachment(attachment_id: str) -> bytes:
    """添付の原本を取得する。"""
    return ApiClient.get_bytes(f"/attachment/{attachment_id}")
