from conftest import OWNER, USER
from mcmanagerbot.services import chains, orders, payments, scheduler
from test_phase3 import setup_shop

TX = "ab" * 32
WALLET_TRON = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"        # a valid base58check address
BSC_WALLET = "0xABCDEF1234567890ABCDEF1234567890ABCDEF12"


class FakeHttp:
    def __init__(self):
        self.responses = {}
        self.calls = []

    async def post(self, url, payload, headers=None):
        self.calls.append((url, payload))
        key = payload.get("method") or url.rsplit("/", 1)[-1]
        r = self.responses[key]
        return r(payload) if callable(r) else r


def bsc_http(amount=12.6, status="0x1", conf=20, ts=2_000_000_000, to=BSC_WALLET, found=True):
    http = FakeHttp()
    data = hex(int(amount * 10 ** 18))
    log = {"address": chains.BSC_USDT, "topics": ["0x" + chains.TRANSFER_SIG, "0x" + "0" * 64,
                                                   "0x" + "0" * 24 + to.lower().removeprefix("0x")], "data": data}
    http.responses = {
        "eth_getTransactionReceipt": {"result": {"status": status, "blockNumber": hex(1000), "logs": [log]} if found else None},
        "eth_blockNumber": {"result": hex(1000 + conf - 1)},
        "eth_getBlockByNumber": {"result": {"timestamp": hex(ts)}},
    }
    return http


def test_tron_address_hex_and_txid_detection():
    assert chains.tron_hex(WALLET_TRON) == chains.TRON_USDT_HEX
    assert chains.tron_hex("notbase58!") is None
    assert chains.find_txid("0x" + TX) == ("bsc_usdt", "0x" + TX)
    assert chains.find_txid("hash: " + TX.upper()) == ("tron_usdt", TX)
    assert chains.find_txid("hello") is None


async def prepare(h, mode, http, wallet_chain="bsc_usdt"):
    await setup_shop(h)
    await h.ctx.db.execute("UPDATE wallets SET address=?, chain=?", (BSC_WALLET, wallet_chain))
    await h.ctx.settings.set("payment_mode", mode)
    await h.ctx.settings.set("price_per_day", 2.0)
    chains.HTTP = http
    await h.press("ads:days:7")                     # total 12.6
    await h.press("ads:paid:1")


async def test_auto_mode_approves_verified_payment(h):
    await prepare(h, "auto", bsc_http())
    await h.say("0x" + TX)
    o = await orders.get(h.ctx, 1)
    assert o["status"] == "awaiting_ad" and o["verify_status"] == "ok" and o["decided_by"] == 0
    assert any("تایید خودکار" in d.get("text", "") for n, d in h.session.calls if n == "EditMessageText")
    assert any("پرداخت شما تایید شد" in d["text"] for n, d in h.session.calls if n == "SendMessage" and d["chat_id"] == USER)


async def test_semi_mode_only_annotates(h):
    await prepare(h, "semi", bsc_http())
    await h.say("0x" + TX)
    o = await orders.get(h.ctx, 1)
    assert o["status"] == "pending_review" and o["verify_status"] == "ok"
    card = [d for n, d in h.session.calls if n == "EditMessageText" and d["chat_id"] == OWNER][-1]["text"]
    assert "بلاکچین" in card and "12.6" in card


async def test_manual_mode_never_calls_network(h):
    http = bsc_http()
    await prepare(h, "manual", http)
    await h.say("0x" + TX)
    assert not http.calls and (await orders.get(h.ctx, 1))["status"] == "pending_review"


import pytest


@pytest.mark.parametrize("kwargs,expect", [({"amount": 5}, "مبلغ کافی نیست"), ({"to": "0x" + "1" * 40}, "وجود ندارد"),
                                           ({"ts": 100}, "قبل از ثبت"), ({"status": "0x0"}, "ناموفق")])
async def test_bad_payments_are_not_auto_approved(h, kwargs, expect):
    await prepare(h, "auto", bsc_http(**kwargs))
    await h.say("0x" + TX)
    o = await orders.get(h.ctx, 1)
    assert o["status"] == "pending_review" and o["verify_status"] == "fail" and expect in o["verify_note"]


async def test_tolerance_accepts_slightly_lower_amount(h):
    await h.ctx.settings.set("unique_amount", False)       # tolerance only applies without exact unique amounts
    await prepare(h, "auto", bsc_http(amount=12.5))        # 12.6 * 0.99 = 12.474
    await h.say("0x" + TX)
    assert (await orders.get(h.ctx, 1))["status"] == "awaiting_ad"


async def test_unconfirmed_then_confirmed_by_scheduler(h):
    http = bsc_http(conf=3)
    await prepare(h, "auto", http)
    await h.say("0x" + TX)
    o = await orders.get(h.ctx, 1)
    assert o["status"] == "pending_review" and o["verify_status"] == "pending"
    http.responses["eth_blockNumber"] = {"result": hex(1030)}
    await scheduler.tick(h.bot, h.ctx, now=o["verify_at"] + 61)
    assert (await orders.get(h.ctx, 1))["status"] == "awaiting_ad"


async def test_rpc_failure_falls_back_to_manual(h):
    http = bsc_http()
    http.responses["eth_getTransactionReceipt"] = lambda p: (_ for _ in ()).throw(TimeoutError())
    await prepare(h, "auto", http)
    await h.say("0x" + TX)
    o = await orders.get(h.ctx, 1)
    assert o["status"] == "pending_review" and o["verify_status"] == "error"


async def test_tron_verification(h):
    http = FakeHttp()
    log = {"address": chains.TRON_USDT_HEX, "topics": [chains.TRANSFER_SIG, "0" * 64, "0" * 24 + chains.TRON_USDT_HEX],
           "data": hex(int(12.6 * 10 ** 6))}
    http.responses = {"gettransactioninfobyid": {"blockNumber": 500, "blockTimeStamp": 2_000_000_000_000,
                                                 "receipt": {"result": "SUCCESS"}, "log": [log]},
                      "getnowblock": {"block_header": {"raw_data": {"number": 530}}}}
    await prepare(h, "auto", http, wallet_chain="tron_usdt")
    await h.ctx.db.execute("UPDATE wallets SET address=?", (WALLET_TRON,))
    # (the fake log pays the contract hex itself, which equals this wallet's hex)
    await h.say(TX)
    o = await orders.get(h.ctx, 1)
    assert o["verify_status"] == "ok" and o["status"] == "awaiting_ad"


async def test_wallet_chain_cycle_and_mode_toggle(h):
    await h.ctx.db.execute("INSERT INTO wallets(network, address) VALUES('USDT (BEP20)', 'aaaaaaaaaaaaaaaaaaaa')")
    assert (await h.ctx.db.fetchone("SELECT chain FROM wallets"))["chain"] == ""
    await h.press("adm:wl:1:chain", uid=OWNER)
    assert (await h.ctx.db.fetchone("SELECT chain FROM wallets"))["chain"] == "bsc_usdt"
    await h.press("adm:st:t:payment_mode", uid=OWNER)
    assert h.ctx.settings.get("payment_mode") == "semi"
