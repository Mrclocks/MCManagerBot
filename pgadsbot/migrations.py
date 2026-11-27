"""Schema migrations. Append only - never edit an existing entry."""

MIGRATIONS: list[str] = [
    # ---- 1: core (phase 1) -------------------------------------------------
    """
    CREATE TABLE users (
        id          INTEGER PRIMARY KEY,
        username    TEXT,
        first_name  TEXT NOT NULL DEFAULT '',
        banned      INTEGER NOT NULL DEFAULT 0,
        created_at  INTEGER NOT NULL,
        last_seen   INTEGER NOT NULL
    );
    CREATE TABLE admins (
        user_id    INTEGER PRIMARY KEY,
        role       TEXT NOT NULL CHECK (role IN ('owner','admin','approver')),
        added_by   INTEGER,
        added_at   INTEGER NOT NULL
    );
    CREATE TABLE settings (
        key    TEXT PRIMARY KEY,
        value  TEXT NOT NULL
    );
    CREATE TABLE texts (
        key    TEXT PRIMARY KEY,
        value  TEXT NOT NULL
    );
    CREATE TABLE ui_buttons (
        key       TEXT PRIMARY KEY,
        label     TEXT,
        style     TEXT,
        emoji_id  TEXT
    );
    CREATE TABLE menu_items (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        parent_id  INTEGER REFERENCES menu_items(id) ON DELETE CASCADE,
        kind       TEXT NOT NULL CHECK (kind IN ('ads','text','url','submenu')),
        title      TEXT NOT NULL,
        payload    TEXT NOT NULL DEFAULT '',
        sort       INTEGER NOT NULL DEFAULT 0,
        join_prev  INTEGER NOT NULL DEFAULT 0,
        style      TEXT,
        emoji_id   TEXT,
        enabled    INTEGER NOT NULL DEFAULT 1,
        system     INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX idx_menu_parent ON menu_items(parent_id, sort);
    CREATE TABLE audit_log (
        id       INTEGER PRIMARY KEY AUTOINCREMENT,
        ts       INTEGER NOT NULL,
        user_id  INTEGER,
        action   TEXT NOT NULL,
        detail   TEXT NOT NULL DEFAULT ''
    );
    INSERT INTO menu_items (parent_id, kind, title, sort, style, system)
    VALUES (NULL, 'ads', '📢 تبلیغات پاسارگارد', 10, 'primary', 1);
    """,
]

MIGRATIONS.append(
    # ---- 2: pricing, wallets, destinations (phase 2) ----------------------------
    """
    CREATE TABLE wallets (
        id       INTEGER PRIMARY KEY AUTOINCREMENT,
        network  TEXT NOT NULL,
        address  TEXT NOT NULL,
        label    TEXT NOT NULL DEFAULT '',
        enabled  INTEGER NOT NULL DEFAULT 1,
        sort     INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE destinations (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        name        TEXT NOT NULL,
        chat_id     INTEGER NOT NULL,
        thread_id   INTEGER,
        enabled     INTEGER NOT NULL DEFAULT 1,
        is_default  INTEGER NOT NULL DEFAULT 0,
        UNIQUE(chat_id, thread_id)
    );
    CREATE TABLE packages (
        id                INTEGER PRIMARY KEY AUTOINCREMENT,
        days              INTEGER NOT NULL UNIQUE,
        discount_percent  REAL NOT NULL DEFAULT 0,
        enabled           INTEGER NOT NULL DEFAULT 1
    );
    INSERT INTO packages(days, discount_percent) VALUES (1, 0), (3, 0), (7, 10), (30, 20);
    """
)

MIGRATIONS.append(
    # ---- 3: orders (phase 3) ------------------------------------------------------
    """
    CREATE TABLE orders (
        id                INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id           INTEGER NOT NULL REFERENCES users(id),
        status            TEXT NOT NULL,
        days              INTEGER NOT NULL,
        per_day           REAL NOT NULL,
        discount_percent  REAL NOT NULL DEFAULT 0,
        total             REAL NOT NULL,
        destination_id    INTEGER,
        receipt_kind      TEXT,
        receipt_text      TEXT,
        receipt_file_id   TEXT,
        receipt_key       TEXT,
        reject_reason     TEXT,
        decided_by        INTEGER,
        decided_at        INTEGER,
        created_at        INTEGER NOT NULL,
        updated_at        INTEGER NOT NULL
    );
    CREATE INDEX idx_orders_user ON orders(user_id, status);
    CREATE INDEX idx_orders_status ON orders(status);
    CREATE INDEX idx_orders_receipt_key ON orders(receipt_key);
    CREATE TABLE order_notifs (
        order_id    INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
        admin_id    INTEGER NOT NULL,
        message_id  INTEGER NOT NULL,
        is_photo    INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (order_id, admin_id)
    );
    """
)

MIGRATIONS.append(
    # ---- 4: ad content & publications (phase 4) --------------------------------------
    """
    ALTER TABLE orders ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE orders ADD COLUMN last_error TEXT;
    CREATE TABLE ad_sources (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        order_id    INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
        chat_id     INTEGER NOT NULL,
        message_id  INTEGER NOT NULL
    );
    CREATE INDEX idx_sources_order ON ad_sources(order_id);
    CREATE TABLE publications (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        order_id        INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
        chat_id         INTEGER NOT NULL,
        thread_id       INTEGER,
        message_ids     TEXT NOT NULL,
        mode            TEXT NOT NULL,
        published_at    INTEGER NOT NULL,
        expires_at      INTEGER NOT NULL,
        reminded        INTEGER NOT NULL DEFAULT 0,
        deleted_at      INTEGER,
        delete_attempts INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX idx_pub_active ON publications(deleted_at, expires_at);
    """
)

MIGRATIONS.append(
    # ---- 5: delivery status of users (phase 5) -------------------------------------------
    """
    ALTER TABLE users ADD COLUMN blocked INTEGER NOT NULL DEFAULT 0;
    """
)

MIGRATIONS.append(
    # ---- 6: on-chain payment verification (phase 6) ------------------------------------------
    """
    ALTER TABLE wallets ADD COLUMN chain TEXT NOT NULL DEFAULT '';
    ALTER TABLE orders ADD COLUMN verify_status TEXT;
    ALTER TABLE orders ADD COLUMN verify_note TEXT;
    ALTER TABLE orders ADD COLUMN verify_at INTEGER NOT NULL DEFAULT 0;
    UPDATE wallets SET chain='bsc_usdt'  WHERE network LIKE '%BEP20%' AND network LIKE '%USDT%';
    UPDATE wallets SET chain='tron_usdt' WHERE network LIKE '%TRC20%' AND network LIKE '%USDT%';
    """
)

MIGRATIONS.append(
    # ---- 7: message tracking for automatic chat clean-up ---------------------------------------
    """
    CREATE TABLE tracked (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        chat_id      INTEGER NOT NULL,
        message_id   INTEGER NOT NULL,
        kind         TEXT NOT NULL,          -- screen | card | notice | hold
        order_id     INTEGER,
        delete_after INTEGER,
        attempts     INTEGER NOT NULL DEFAULT 0,
        UNIQUE(chat_id, message_id)
    );
    CREATE INDEX idx_tracked_chat ON tracked(chat_id, kind);
    CREATE INDEX idx_tracked_due ON tracked(delete_after);
    """
)

MIGRATIONS.append(
    # ---- 8: persistent FSM, txid de-duplication, archive snapshots, tickets, richer menu & clean-up ------------
    """
    CREATE TABLE fsm (
        key    TEXT PRIMARY KEY,
        state  TEXT,
        data   TEXT NOT NULL DEFAULT '{}'
    );
    CREATE TABLE used_txids (
        txid      TEXT PRIMARY KEY,           -- bare lower-case 64-hex hash (no 0x)
        order_id  INTEGER NOT NULL,
        at        INTEGER NOT NULL
    );
    ALTER TABLE orders ADD COLUMN txid TEXT;
    ALTER TABLE orders ADD COLUMN ad_rev INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE orders ADD COLUMN nudged INTEGER NOT NULL DEFAULT 0;
    CREATE INDEX idx_orders_txid ON orders(txid);

    ALTER TABLE tracked ADD COLUMN created_at INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE tracked ADD COLUMN ticket_id INTEGER;

    CREATE TABLE tickets (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id     INTEGER NOT NULL,
        kind        TEXT NOT NULL CHECK (kind IN ('support','service')),
        status      TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','answered','closed')),
        subject     TEXT NOT NULL DEFAULT '',
        created_at  INTEGER NOT NULL,
        updated_at  INTEGER NOT NULL,
        closed_by   INTEGER,
        close_note  TEXT
    );
    CREATE INDEX idx_tickets_user ON tickets(user_id, kind, status);
    CREATE INDEX idx_tickets_status ON tickets(status, updated_at);
    CREATE TABLE ticket_msgs (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        ticket_id   INTEGER NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
        sender      TEXT NOT NULL CHECK (sender IN ('user','admin')),
        admin_id    INTEGER,
        chat_id     INTEGER NOT NULL,
        message_id  INTEGER NOT NULL,
        preview     TEXT NOT NULL DEFAULT '',
        created_at  INTEGER NOT NULL
    );
    CREATE INDEX idx_tmsg_ticket ON ticket_msgs(ticket_id, id);
    CREATE TABLE ticket_notifs (
        ticket_id   INTEGER NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
        admin_id    INTEGER NOT NULL,
        message_id  INTEGER NOT NULL,
        is_media    INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (ticket_id, admin_id, message_id)
    );

    -- menu: two new system kinds (support / service request) -> rebuild the table to widen the CHECK
    CREATE TABLE menu_items_new (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        parent_id  INTEGER REFERENCES menu_items(id) ON DELETE CASCADE,
        kind       TEXT NOT NULL CHECK (kind IN ('ads','text','url','submenu','support','service')),
        title      TEXT NOT NULL,
        payload    TEXT NOT NULL DEFAULT '',
        sort       INTEGER NOT NULL DEFAULT 0,
        join_prev  INTEGER NOT NULL DEFAULT 0,
        style      TEXT,
        emoji_id   TEXT,
        enabled    INTEGER NOT NULL DEFAULT 1,
        system     INTEGER NOT NULL DEFAULT 0
    );
    INSERT INTO menu_items_new(id, parent_id, kind, title, payload, sort, join_prev, style, emoji_id, enabled, system)
        SELECT id, parent_id, kind, title, payload, sort, join_prev, style, emoji_id, enabled, system FROM menu_items;
    DROP TABLE menu_items;
    ALTER TABLE menu_items_new RENAME TO menu_items;
    CREATE INDEX idx_menu_parent ON menu_items(parent_id, sort);

    -- default main-menu buttons, right under the ads button (existing custom buttons move below them)
    UPDATE menu_items SET sort=sort+100 WHERE parent_id IS NULL AND kind<>'ads';
    INSERT INTO menu_items(parent_id, kind, title, payload, sort, join_prev, style, enabled, system) VALUES
        (NULL, 'service', '🛎 درخواست خدمات', '', 15, 1, 'primary', 0, 1),
        (NULL, 'url', '📣 کانال پاسارگارد', 'https://t.me/Pasar_Guard', 20, 0, NULL, 1, 0),
        (NULL, 'url', '💬 گروه پاسارگارد', 'https://t.me/PasarGuardGP', 30, 1, NULL, 1, 0),
        (NULL, 'support', '🆘 پشتیبانی', '', 40, 0, 'danger', 1, 1);
    """
)

MIGRATIONS.append(
    # ---- 9: languages (fa/en) ----------------------------------------------------------------
    """
    ALTER TABLE users ADD COLUMN lang TEXT;
    UPDATE users SET lang='fa';              -- users that already use the bot keep Persian; only NEW users are asked
    CREATE TABLE texts_new (
        key    TEXT NOT NULL,
        lang   TEXT NOT NULL DEFAULT 'fa',
        value  TEXT NOT NULL,
        PRIMARY KEY (key, lang)
    );
    INSERT INTO texts_new(key, lang, value) SELECT key, 'fa', value FROM texts;
    DROP TABLE texts;
    ALTER TABLE texts_new RENAME TO texts;
    ALTER TABLE ui_buttons ADD COLUMN label_en TEXT;
    ALTER TABLE menu_items ADD COLUMN title_en TEXT;
    ALTER TABLE menu_items ADD COLUMN payload_en TEXT;
    UPDATE menu_items SET title_en='📢 PasarGuard Ads'      WHERE kind='ads';
    UPDATE menu_items SET title_en='🛎 Service request'     WHERE kind='service';
    UPDATE menu_items SET title_en='🆘 Support'             WHERE kind='support';
    UPDATE menu_items SET title_en='📣 PasarGuard Channel'  WHERE kind='url' AND payload='https://t.me/Pasar_Guard';
    UPDATE menu_items SET title_en='💬 PasarGuard Group'    WHERE kind='url' AND payload='https://t.me/PasarGuardGP';
    """
)


MIGRATIONS.append(
    # ---- 10: the default main-menu buttons can never be deleted (only switched on/off) ---------------
    """
    UPDATE menu_items SET system=1 WHERE kind IN ('ads','support','service');
    UPDATE menu_items SET system=1 WHERE kind='url' AND payload IN ('https://t.me/Pasar_Guard','https://t.me/PasarGuardGP');
    """
)


MIGRATIONS.append(
    # ---- 11: free payments (donate / service payment / payment requests from support) -----------------
    """
    -- wallets get a scope: 'ads' (the buyers' wallets) or a custom wallet list for 'donate' / 'service' payments
    ALTER TABLE wallets ADD COLUMN scope TEXT NOT NULL DEFAULT 'ads';

    CREATE TABLE pay_requests (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        kind            TEXT NOT NULL CHECK (kind IN ('support','donate','service')),
        user_id         INTEGER NOT NULL REFERENCES users(id),
        ticket_id       INTEGER,
        amount          REAL NOT NULL,
        note            TEXT NOT NULL DEFAULT '',
        wallet_network  TEXT,
        wallet_address  TEXT,
        status          TEXT NOT NULL,
        receipt_kind    TEXT,
        receipt_text    TEXT,
        receipt_file_id TEXT,
        receipt_key     TEXT,
        reject_reason   TEXT,
        created_by      INTEGER,
        decided_by      INTEGER,
        decided_at      INTEGER,
        created_at      INTEGER NOT NULL,
        updated_at      INTEGER NOT NULL
    );
    CREATE INDEX idx_payreq_user ON pay_requests(user_id, status);
    CREATE INDEX idx_payreq_status ON pay_requests(status);
    CREATE INDEX idx_payreq_ticket ON pay_requests(ticket_id);
    CREATE TABLE pay_notifs (
        req_id      INTEGER NOT NULL REFERENCES pay_requests(id) ON DELETE CASCADE,
        admin_id    INTEGER NOT NULL,
        message_id  INTEGER NOT NULL,
        is_photo    INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (req_id, admin_id)
    );

    -- menu: two new system kinds -> rebuild the table to widen the CHECK
    CREATE TABLE menu_items_new (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        parent_id   INTEGER REFERENCES menu_items(id) ON DELETE CASCADE,
        kind        TEXT NOT NULL CHECK (kind IN ('ads','text','url','submenu','support','service','donate','pay_service')),
        title       TEXT NOT NULL,
        payload     TEXT NOT NULL DEFAULT '',
        sort        INTEGER NOT NULL DEFAULT 0,
        join_prev   INTEGER NOT NULL DEFAULT 0,
        style       TEXT,
        emoji_id    TEXT,
        enabled     INTEGER NOT NULL DEFAULT 1,
        system      INTEGER NOT NULL DEFAULT 0,
        title_en    TEXT,
        payload_en  TEXT
    );
    INSERT INTO menu_items_new(id, parent_id, kind, title, payload, sort, join_prev, style, emoji_id, enabled, system,
                               title_en, payload_en)
        SELECT id, parent_id, kind, title, payload, sort, join_prev, style, emoji_id, enabled, system,
               title_en, payload_en FROM menu_items;
    DROP TABLE menu_items;
    ALTER TABLE menu_items_new RENAME TO menu_items;
    CREATE INDEX idx_menu_parent ON menu_items(parent_id, sort);

    -- the two new main buttons exist from the start but are switched OFF (turn them on from the menu editor)
    INSERT INTO menu_items(parent_id, kind, title, title_en, payload, sort, join_prev, style, enabled, system) VALUES
        (NULL, 'pay_service', '💳 پرداخت خدمات', '💳 Service payment', '', 45, 0, 'primary', 0, 1),
        (NULL, 'donate',      '💝 دونیت',        '💝 Donate',          '', 50, 1, 'success', 0, 1);
    """
)
