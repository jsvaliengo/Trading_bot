"""
PIX "copia e cola" estático com valor (BR Code, padrão EMV MPM do Banco Central) para o cliente comprar créditos.
Só gera texto: chave/nome/cidade do recebedor vêm do env (config.PIX_*), nunca do repositório.
"""
from __future__ import annotations

import unicodedata


def _tlv(tag: str, value: str) -> str:
    return f"{tag}{len(value):02d}{value}"


def _ascii(s: str, limit: int) -> str:
    """Sem acento, maiúsculo, truncado — o campo do recebedor no BR Code é ASCII curto."""
    plain = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    return plain.upper().strip()[:limit]


def crc16(data: str) -> str:
    """CRC16-CCITT (polinômio 0x1021, inicial 0xFFFF) do payload, em hex maiúsculo."""
    crc = 0xFFFF
    for byte in data.encode("utf-8"):
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) if crc & 0x8000 else (crc << 1)
            crc &= 0xFFFF
    return f"{crc:04X}"


def br_code(key: str, name: str, city: str, amount_brl: float, txid: str = "***", description: str = "Creditos") -> str:
    account = _tlv("00", "br.gov.bcb.pix") + _tlv("01", key) + _tlv("02", description)
    payload = (_tlv("00", "01") + _tlv("01", "11") + _tlv("26", account) + _tlv("52", "0000") + _tlv("53", "986")
               + _tlv("54", f"{amount_brl:.2f}") + _tlv("58", "BR") + _tlv("59", _ascii(name, 25)) + _tlv("60", _ascii(city, 15))
               + _tlv("62", _tlv("05", txid)) + "6304")
    return payload + crc16(payload)


def qr_svg(code: str) -> str:
    import segno
    return segno.make(code, error="m").svg_inline(scale=4, dark="#000", light="#fff")
