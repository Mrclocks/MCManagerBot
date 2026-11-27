"""On-chain verification of USDT payments (BSC BEP20 and TRON TRC20). Free public endpoints, no keys needed."""
from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass

import aiohttp

log = logging.getLogger("mcmanagerbot.chains")

CHAINS = {
    "": "خاموش (فقط دستی)",
    "bsc_usdt": "USDT BEP20",
    "tron_usdt": "USDT TRC20",
}

BSC_RPC = "https://bsc-dataseed.binance.org/"
BSC_USDT = "0x55d398326f99059ff775485246999027b3197955"
BSC_DECIMALS = 18
BSC_CONFIRMATIONS = 12

TRON_API = "https://api.trongrid.io"
TRON_USDT_HEX = "a614f803b6fd780986a42c78ec9c7f77e6ded13c"     # TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t
TRON_DECIMALS = 6
TRON_CONFIRMATIONS = 19

TRANSFER_SIG = "ddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
TX_RE = re.compile(r"\b(0x)?([0-9a-fA-F]{64})\b")

_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def find_txid(text: str) -> tuple[str, str] | None:
    """('bsc_usdt'|'tron_usdt', txid) guessed from a receipt text."""
    m = TX_RE.search(text or "")
    if not m:
        return None
    return ("bsc_usdt", "0x" + m.group(2).lower()) if m.group(1) else ("tron_usdt", m.group(2).lower())


def bare_txid(text: str) -> str | None:
    """The hash as bare lower-case hex (no 0x): the same payment can't be re-used by changing its spelling."""
    found = find_txid(text)
    return found[1].removeprefix("0x") if found else None


def candidates(found: tuple[str, str]) -> list[tuple[str, str]]:
    """Chains a hash may belong to. A 0x-prefixed hash is EVM (BSC); a bare one may be TRON or BSC
    (some wallets/exchanges show BSC hashes without the prefix)."""
    chain, txid = found
    if chain == "bsc_usdt":
        return [found]
    return [("tron_usdt", txid), ("bsc_usdt", "0x" + txid)]


def tron_hex(address: str) -> str | None:
    """Base58Check Tron address -> 20-byte hex (without 0x41 prefix)."""
    n = 0
    for ch in address:
        i = _B58.find(ch)
        if i < 0:
            return None
        n = n * 58 + i
    raw = n.to_bytes(25, "big", signed=False) if n.bit_length() <= 200 else b""
    return raw[1:21].hex() if len(raw) == 25 and raw[0] == 0x41 else None


@dataclass
class Verdict:
    status: str          # ok | fail | pending | error | check (correct payment but needs a human: amount differs)
    note: str
    amount: float = 0.0
    found: bool = True   # False: the transaction does not exist (yet) on this chain


class Http:
    async def post(self, url: str, payload: dict, headers: dict | None = None) -> dict:
        timeout = aiohttp.ClientTimeout(total=12)
        async with aiohttp.ClientSession(timeout=timeout) as s:
            async with s.post(url, json=payload, headers=headers or {}) as r:
                r.raise_for_status()
                return await r.json(content_type=None)


HTTP: Http = Http()


async def _rpc(method: str, params: list):
    data = await HTTP.post(BSC_RPC, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    if "error" in data:
        raise RuntimeError(str(data["error"])[:100])
    return data.get("result")


async def verify_bsc(txid: str, to_addr: str, min_amount: float, since: int) -> Verdict:
    rc = await _rpc("eth_getTransactionReceipt", [txid])
    if not rc:
        return Verdict("pending", "تراکنش هنوز در شبکه پیدا نشد (ممکن است در حال تایید باشد)", found=False)
    if rc.get("status") != "0x1":
        return Verdict("fail", "تراکنش در بلاکچین ناموفق بوده است")
    want = to_addr.lower().removeprefix("0x")
    amount = 0.0
    for lg in rc.get("logs", []):
        t = lg.get("topics", [])
        if (lg.get("address", "").lower() == BSC_USDT and len(t) == 3 and t[0].lower().removeprefix("0x") == TRANSFER_SIG
                and t[2].lower()[-40:] == want):
            amount += int(lg["data"], 16) / 10 ** BSC_DECIMALS
    if amount == 0:
        return Verdict("fail", "در این تراکنش انتقال USDT به ولت شما وجود ندارد")
    block = int(rc["blockNumber"], 16)
    latest = int(await _rpc("eth_blockNumber", []), 16)
    conf = latest - block + 1
    blk = await _rpc("eth_getBlockByNumber", [hex(block), False])
    ts = int(blk["timestamp"], 16)
    return _judge(amount, min_amount, conf, BSC_CONFIRMATIONS, ts, since, "USDT BEP20")


async def verify_tron(txid: str, to_addr: str, min_amount: float, since: int) -> Verdict:
    headers = {"TRON-PRO-API-KEY": os.environ["TRONGRID_API_KEY"]} if os.environ.get("TRONGRID_API_KEY") else {}
    info = await HTTP.post(f"{TRON_API}/wallet/gettransactioninfobyid", {"value": txid}, headers)
    if not info:
        return Verdict("pending", "تراکنش هنوز در شبکه پیدا نشد (ممکن است در حال تایید باشد)", found=False)
    if (info.get("receipt") or {}).get("result") not in (None, "SUCCESS"):
        return Verdict("fail", "تراکنش در بلاکچین ناموفق بوده است")
    want = tron_hex(to_addr)
    if not want:
        return Verdict("error", "آدرس ولت TRON نامعتبر است")
    amount = 0.0
    for lg in info.get("log", []):
        t = lg.get("topics", [])
        if lg.get("address", "").lower() == TRON_USDT_HEX and len(t) == 3 and t[0].lower() == TRANSFER_SIG \
                and t[2].lower()[-40:] == want:
            amount += int(lg["data"], 16) / 10 ** TRON_DECIMALS
    if amount == 0:
        return Verdict("fail", "در این تراکنش انتقال USDT به ولت شما وجود ندارد")
    now = await HTTP.post(f"{TRON_API}/wallet/getnowblock", {}, headers)
    latest = now["block_header"]["raw_data"]["number"]
    conf = latest - info["blockNumber"] + 1
    ts = int(info.get("blockTimeStamp", 0)) // 1000
    return _judge(amount, min_amount, conf, TRON_CONFIRMATIONS, ts, since, "USDT TRC20")


def _judge(amount: float, need: float, conf: int, need_conf: int, ts: int, since: int, label: str) -> Verdict:
    if ts < since - 600:
        return Verdict("fail", "این تراکنش قبل از ثبت سفارش انجام شده است", amount)
    if amount + 1e-9 < need:
        return Verdict("fail", f"مبلغ کافی نیست: {amount:g} {label} (لازم: {need:g})", amount)
    if conf < need_conf:
        return Verdict("pending", f"مبلغ درست ({amount:g} {label}) ولی تاییدها کم است ({conf}/{need_conf})", amount)
    return Verdict("ok", f"✅ تراکنش روی بلاکچین تایید شد: {amount:g} {label}، {conf} تایید", amount)


async def verify(chain: str, txid: str, to_addr: str, min_amount: float, since: int) -> Verdict:
    try:
        if chain == "bsc_usdt":
            return await verify_bsc(txid, to_addr, min_amount, since)
        if chain == "tron_usdt":
            return await verify_tron(txid, to_addr, min_amount, since)
        return Verdict("error", "شبکه پشتیبانی نمی‌شود")
    except Exception as e:  # network / RPC problems must never break the order flow
        log.warning("chain verify failed: %s", e)
        return Verdict("error", f"بررسی بلاکچین ممکن نشد ({type(e).__name__})")
