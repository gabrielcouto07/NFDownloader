"""Legacy NF-e modules kept outside the NFS-e main flow."""

from app.legacy.sefaz_client import SefazClient, sefaz_client

__all__ = ["SefazClient", "sefaz_client"]
