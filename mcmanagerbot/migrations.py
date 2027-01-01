"""Schema migrations. Append only - never edit an entry that has been released."""

MIGRATIONS: list[str] = [
    # ---- 1: MrClock manager schema --------------------------------------------------------------
    """
    CREATE TABLE users (
        id          INTEGER PRIMARY KEY,
        username    TEXT,
        first_name  TEXT NOT NULL DEFAULT '',
        banned      INTEGER NOT NULL DEFAULT 0,
        blocked     INTEGER NOT NULL DEFAULT 0,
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
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        parent_id   INTEGER REFERENCES menu_items(id) ON DELETE CASCADE,
        kind        TEXT NOT NULL CHECK (kind IN ('text','url','submenu','feature','bug','pm','donate')),
        title       TEXT NOT NULL,
        payload     TEXT NOT NULL DEFAULT '',
        sort        INTEGER NOT NULL DEFAULT 0,
        join_prev   INTEGER NOT NULL DEFAULT 0,
        style       TEXT,
        emoji_id    TEXT,
        enabled     INTEGER NOT NULL DEFAULT 1,
        system      INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX idx_menu_parent ON menu_items(parent_id, sort);
    CREATE TABLE audit_log (
        id       INTEGER PRIMARY KEY AUTOINCREMENT,
        ts       INTEGER NOT NULL,
        user_id  INTEGER,
        action   TEXT NOT NULL,
        detail   TEXT NOT NULL DEFAULT ''
    );
    CREATE TABLE wallets (
        id       INTEGER PRIMARY KEY AUTOINCREMENT,
        network  TEXT NOT NULL,
        address  TEXT NOT NULL,
        label    TEXT NOT NULL DEFAULT '',
        enabled  INTEGER NOT NULL DEFAULT 1,
        sort     INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE tracked (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        chat_id      INTEGER NOT NULL,
        message_id   INTEGER NOT NULL,
        kind         TEXT NOT NULL,          -- screen | card | notice | action | keep | hold
        ticket_id    INTEGER,
        req_id       INTEGER,
        delete_after INTEGER,
        attempts     INTEGER NOT NULL DEFAULT 0,
        created_at   INTEGER NOT NULL DEFAULT 0,
        UNIQUE(chat_id, message_id)
    );
    CREATE INDEX idx_tracked_chat ON tracked(chat_id, kind);
    CREATE INDEX idx_tracked_due ON tracked(delete_after);
    CREATE TABLE fsm (
        key    TEXT PRIMARY KEY,
        state  TEXT,
        data   TEXT NOT NULL DEFAULT '{}'
    );

    -- conversations: feature requests, bug reports and personal messages, each in a category
    CREATE TABLE tickets (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id     INTEGER NOT NULL,
        kind        TEXT NOT NULL CHECK (kind IN ('feature','bug','pm')),
        category    TEXT NOT NULL DEFAULT 'bot' CHECK (category IN ('bot','migration','template')),
        status      TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','answered','closed')),
        subject     TEXT NOT NULL DEFAULT '',
        created_at  INTEGER NOT NULL,
        updated_at  INTEGER NOT NULL,
        closed_by   INTEGER,
        close_note  TEXT
    );
    CREATE INDEX idx_tickets_user ON tickets(user_id, kind, status);
    CREATE INDEX idx_tickets_queue ON tickets(kind, status, category, updated_at);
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

    -- payments: donations and payment requests an admin sends under a conversation
    CREATE TABLE pay_requests (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        kind            TEXT NOT NULL CHECK (kind IN ('donate','support')),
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
    CREATE INDEX idx_payreq_status ON pay_requests(status, updated_at);
    CREATE INDEX idx_payreq_ticket ON pay_requests(ticket_id);
    CREATE INDEX idx_payreq_receipt ON pay_requests(receipt_key);
    CREATE TABLE pay_notifs (
        req_id      INTEGER NOT NULL REFERENCES pay_requests(id) ON DELETE CASCADE,
        admin_id    INTEGER NOT NULL,
        message_id  INTEGER NOT NULL,
        is_photo    INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (req_id, admin_id)
    );

    -- main menu: feature request + bug report, personal message + donate
    INSERT INTO menu_items(parent_id, kind, title, sort, join_prev, style, enabled, system) VALUES
        (NULL, 'feature', '💡 درخواست فیچر', 10, 0, 'primary', 1, 1),
        (NULL, 'bug',     '🐞 گزارش باگ',     20, 1, 'primary', 1, 1),
        (NULL, 'pm',      '✉️ پیام شخصی',     30, 0, 'primary', 1, 1),
        (NULL, 'donate',  '💝 دونیت',         40, 1, 'success', 1, 1);

    -- default donation wallets (the owner can change them in the admin panel)
    INSERT INTO wallets(network, address, label, sort) VALUES
        ('USDT (BEP20)', '0x3c900ac7f94398aBA69B5B7f32D69F423A93E1CC', '', 10),
        ('TRON (TRC20)', 'TERWpbu5oN6td694YcQZCEJvxoz5Ecm6n3', '', 20);
    """,
    # ---- 2: "my messages" menu button (menu kind 'mine'); full text of ticket messages for the merged admin card --
    """
    CREATE TABLE menu_items_new (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        parent_id   INTEGER REFERENCES menu_items(id) ON DELETE CASCADE,
        kind        TEXT NOT NULL CHECK (kind IN ('text','url','submenu','feature','bug','pm','donate','mine')),
        title       TEXT NOT NULL,
        payload     TEXT NOT NULL DEFAULT '',
        sort        INTEGER NOT NULL DEFAULT 0,
        join_prev   INTEGER NOT NULL DEFAULT 0,
        style       TEXT,
        emoji_id    TEXT,
        enabled     INTEGER NOT NULL DEFAULT 1,
        system      INTEGER NOT NULL DEFAULT 0
    );
    INSERT INTO menu_items_new SELECT id, parent_id, kind, title, payload, sort, join_prev, style, emoji_id, enabled, system
        FROM menu_items;
    DROP TABLE menu_items;
    ALTER TABLE menu_items_new RENAME TO menu_items;
    CREATE INDEX idx_menu_parent ON menu_items(parent_id, sort);
    ALTER TABLE ticket_msgs ADD COLUMN body TEXT NOT NULL DEFAULT '';
    """,
    # ---- personal messages have no category picker: they are filed under 'general' ----------------------------------
    """
    CREATE TABLE tickets_new (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id     INTEGER NOT NULL,
        kind        TEXT NOT NULL CHECK (kind IN ('feature','bug','pm')),
        category    TEXT NOT NULL DEFAULT 'bot' CHECK (category IN ('bot','migration','template','general')),
        status      TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','answered','closed')),
        subject     TEXT NOT NULL DEFAULT '',
        created_at  INTEGER NOT NULL,
        updated_at  INTEGER NOT NULL,
        closed_by   INTEGER,
        close_note  TEXT
    );
    INSERT INTO tickets_new SELECT id, user_id, kind, category, status, subject, created_at, updated_at, closed_by,
        close_note FROM tickets;
    DROP TABLE tickets;
    ALTER TABLE tickets_new RENAME TO tickets;
    CREATE INDEX idx_tickets_user ON tickets(user_id, kind, status);
    CREATE INDEX idx_tickets_queue ON tickets(kind, status, category, updated_at);
    """,
    # ---- 4: what a conversation message was (type, file, formatted text) so it can be shown again without the chat copy --
    """
    ALTER TABLE ticket_msgs ADD COLUMN ctype TEXT;
    ALTER TABLE ticket_msgs ADD COLUMN file_id TEXT;
    ALTER TABLE ticket_msgs ADD COLUMN html TEXT NOT NULL DEFAULT '';
    """,
    # ---- 5: internal notes in a conversation ('note'), and the ids of every copy of an answer in the user's chat --------
    """
    CREATE TABLE ticket_msgs_new (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        ticket_id   INTEGER NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
        sender      TEXT NOT NULL CHECK (sender IN ('user','admin','note')),
        admin_id    INTEGER,
        chat_id     INTEGER NOT NULL,
        message_id  INTEGER NOT NULL,
        preview     TEXT NOT NULL DEFAULT '',
        created_at  INTEGER NOT NULL,
        body        TEXT NOT NULL DEFAULT '',
        ctype       TEXT,
        file_id     TEXT,
        html        TEXT NOT NULL DEFAULT '',
        copies      TEXT NOT NULL DEFAULT ''
    );
    INSERT INTO ticket_msgs_new(id, ticket_id, sender, admin_id, chat_id, message_id, preview, created_at, body, ctype,
        file_id, html) SELECT id, ticket_id, sender, admin_id, chat_id, message_id, preview, created_at, body, ctype,
        file_id, html FROM ticket_msgs;
    DROP TABLE ticket_msgs;
    ALTER TABLE ticket_msgs_new RENAME TO ticket_msgs;
    CREATE INDEX idx_tmsg_ticket ON ticket_msgs(ticket_id, id);
    """,
    # ---- 6: ready answers (⚡️) an admin sends to a conversation with one tap -------------------------------------------
    """
    CREATE TABLE canned (
        id      INTEGER PRIMARY KEY AUTOINCREMENT,
        title   TEXT NOT NULL,
        body    TEXT NOT NULL,
        sort    INTEGER NOT NULL DEFAULT 0
    );
    INSERT INTO canned(title, body, sort) VALUES
        ('🙏 دریافت شد', 'سلام {name} عزیز، پیامتان رسید. بررسی می‌کنیم و نتیجه را همین‌جا خبر می‌دهیم.', 10),
        ('🔍 جزئیات بیشتر', 'برای بررسی دقیق‌تر لطفاً این‌ها را بفرستید:
• نسخه‌ای که استفاده می‌کنید
• مراحلی که به خطا رسید
• اسکرین‌شات یا متن خطا', 20),
        ('✅ رفع شد', 'مشکل رفع شد ✅ لطفاً دوباره امتحان کنید و نتیجه را خبر دهید.', 30),
        ('💡 ثبت شد', 'ممنون از پیشنهادتان {name} عزیز! در فهرست کارها ثبت شد.', 40);
    """,
    # ---- 7: bug stages, the conversation a duplicate belongs to, the reminder before an automatic close ---------------
    """
    ALTER TABLE tickets ADD COLUMN stage TEXT;
    ALTER TABLE tickets ADD COLUMN dup_of INTEGER;
    ALTER TABLE tickets ADD COLUMN reminded_at INTEGER;
    CREATE INDEX idx_tickets_dup ON tickets(dup_of);
    """,
    # ---- 8: one notification per conversation in the user's chat, what the user has read, how it was closed ----------
    """
    ALTER TABLE tickets ADD COLUMN user_seen INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE tickets ADD COLUMN user_notif INTEGER;
    ALTER TABLE tickets ADD COLUMN close_kind TEXT;
    UPDATE tickets SET user_seen = COALESCE((SELECT MAX(m.id) FROM ticket_msgs m WHERE m.ticket_id = tickets.id), 0);
    UPDATE tickets SET close_kind = CASE
        WHEN close_note LIKE 'تکراری از%' THEN 'duplicate'
        WHEN close_note LIKE 'بسته شدن خودکار%' THEN 'auto'
        WHEN closed_by = user_id THEN 'user'
        WHEN close_note IS NOT NULL AND close_note <> '' THEN 'rejected'
        ELSE 'solved' END
        WHERE status = 'closed';
    """,
    # ---- 9: a payment request is part of its conversation (its line shows the request and its live status) ------------
    """
    ALTER TABLE ticket_msgs ADD COLUMN req_id INTEGER;
    """,
    # ---- 10: group management (Rose-like): groups, members seen, warnings, notes, filters, blocklist, captcha ---------
    """
    CREATE TABLE groups (
        chat_id   INTEGER PRIMARY KEY,
        title     TEXT NOT NULL DEFAULT '',
        added_by  INTEGER,
        added_at  INTEGER NOT NULL,
        conf      TEXT NOT NULL DEFAULT '{}'
    );
    CREATE TABLE group_members (
        chat_id     INTEGER NOT NULL,
        user_id     INTEGER NOT NULL,
        username    TEXT,
        first_name  TEXT NOT NULL DEFAULT '',
        last_seen   INTEGER NOT NULL,
        PRIMARY KEY (chat_id, user_id)
    );
    CREATE INDEX idx_gmembers_username ON group_members(chat_id, username COLLATE NOCASE);
    CREATE TABLE group_warns (
        id        INTEGER PRIMARY KEY AUTOINCREMENT,
        chat_id   INTEGER NOT NULL,
        user_id   INTEGER NOT NULL,
        reason    TEXT NOT NULL DEFAULT '',
        by_id     INTEGER,
        ts        INTEGER NOT NULL
    );
    CREATE INDEX idx_gwarns ON group_warns(chat_id, user_id);
    CREATE TABLE group_notes (
        chat_id  INTEGER NOT NULL,
        name     TEXT NOT NULL,
        html     TEXT NOT NULL DEFAULT '',
        ctype    TEXT,
        file_id  TEXT,
        PRIMARY KEY (chat_id, name)
    );
    CREATE TABLE group_filters (
        chat_id  INTEGER NOT NULL,
        keyword  TEXT NOT NULL,
        html     TEXT NOT NULL DEFAULT '',
        ctype    TEXT,
        file_id  TEXT,
        PRIMARY KEY (chat_id, keyword)
    );
    CREATE TABLE group_blocklist (
        chat_id  INTEGER NOT NULL,
        word     TEXT NOT NULL,
        PRIMARY KEY (chat_id, word)
    );
    CREATE TABLE group_captcha (
        chat_id     INTEGER NOT NULL,
        user_id     INTEGER NOT NULL,
        message_id  INTEGER,
        deadline    INTEGER NOT NULL,
        PRIMARY KEY (chat_id, user_id)
    );
    CREATE INDEX idx_gcaptcha_due ON group_captcha(deadline);
    """,
    # ---- 11: quick replies (they replace notes and filters), groups stay known after the bot leaves, default blocklist --
    """
    CREATE TABLE group_replies (
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        chat_id       INTEGER,                         -- NULL = every group
        triggers      TEXT NOT NULL,                   -- one per line, normalized
        match         TEXT NOT NULL DEFAULT 'start' CHECK (match IN ('exact','start','contains')),
        html          TEXT NOT NULL DEFAULT '',
        ctype         TEXT,
        file_id       TEXT,
        buttons       TEXT NOT NULL DEFAULT '[]',      -- JSON list of {text, emoji, style, kind, value, join}
        rich          INTEGER NOT NULL DEFAULT 0,
        title         TEXT NOT NULL DEFAULT '',        -- rich: heading
        footer        TEXT NOT NULL DEFAULT '',        -- rich: footer
        align         TEXT NOT NULL DEFAULT 'center',  -- rich: buttons alignment
        who           TEXT NOT NULL DEFAULT 'all' CHECK (who IN ('all','admins')),
        to_reply      INTEGER NOT NULL DEFAULT 1,      -- answer the message the trigger replied to
        del_trigger   INTEGER NOT NULL DEFAULT 0,
        only_sender   INTEGER NOT NULL DEFAULT 0,      -- ephemeral: only the person who wrote the trigger sees it
        autodel       INTEGER NOT NULL DEFAULT 0,      -- seconds; 0 = keep
        cooldown      INTEGER NOT NULL DEFAULT 30,     -- seconds between two answers of this reply in one group
        enabled       INTEGER NOT NULL DEFAULT 1,
        sort          INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX idx_greplies_chat ON group_replies(chat_id, enabled);
    INSERT INTO group_replies(chat_id, triggers, match, html, ctype, file_id, sort)
        SELECT chat_id, '#' || name, 'start', html, ctype, file_id, 100 FROM group_notes;
    INSERT INTO group_replies(chat_id, triggers, match, html, ctype, file_id, sort)
        SELECT chat_id, keyword, 'contains', html, ctype, file_id, 200 FROM group_filters;
    DROP TABLE group_notes;
    DROP TABLE group_filters;
    INSERT INTO group_replies(chat_id, triggers, match, html, buttons, sort) VALUES
        (NULL, '#باگ', 'start', '🐞 برای <b>گزارش باگ</b> از ربات اقدام کنید 👇',
         '[{"text": "🐞 گزارش باگ", "emoji": null, "style": "danger", "kind": "url", "value": "https://t.me/mrclocksupportbot?start=bug", "join": false}]', 10),
        (NULL, '#درخواست', 'start', '💡 برای <b>درخواست فیچر جدید</b> از ربات اقدام کنید 👇',
         '[{"text": "💡 درخواست فیچر", "emoji": null, "style": "success", "kind": "url", "value": "https://t.me/mrclocksupportbot?start=feature", "join": false}]', 20),
        (NULL, '#شخصی', 'start', '✉️ برای <b>پیام شخصی</b> از ربات اقدام کنید 👇',
         '[{"text": "✉️ پیام شخصی", "emoji": null, "style": "primary", "kind": "url", "value": "https://t.me/mrclocksupportbot?start=pm", "join": false}]', 30),
        (NULL, '#قوانین', 'start', '📜 <b>قوانین گروه:</b>',
         '[{"text": "📜 مشاهده‌ی قوانین", "emoji": null, "style": "danger", "kind": "url", "value": "https://t.me/MrClock_Chat/150", "join": false}]', 40);
    ALTER TABLE groups ADD COLUMN active INTEGER NOT NULL DEFAULT 1;
    INSERT OR IGNORE INTO group_blocklist(chat_id, word) SELECT g.chat_id, w.column1 FROM groups g,
        (VALUES ('کیر'), ('کیری'), ('تخمی'), ('کس کش'), ('کص کش'), ('حرومزاده'), ('حرومی'), ('جنده'), ('مادر'), ('مادرجنده'), ('جاکش'), ('کونکش'), ('کون'), ('کسشر'), ('کسشعر'), ('تبلیغ')) w;
    """,
    # 12: a group can switch off a shared quick reply; the latest send error of a reply is kept for the panel
    """
    CREATE TABLE group_reply_off (
        chat_id   INTEGER NOT NULL,
        reply_id  INTEGER NOT NULL,
        PRIMARY KEY (chat_id, reply_id)
    );
    ALTER TABLE group_replies ADD COLUMN last_error TEXT NOT NULL DEFAULT '';
    """,
    # 13: the captcha is a small sum to solve (its answer is kept); usernames are looked up / cleared across chats
    """
    ALTER TABLE group_captcha ADD COLUMN answer INTEGER;
    CREATE INDEX idx_gmembers_uname ON group_members(username COLLATE NOCASE);
    CREATE INDEX idx_users_username ON users(username COLLATE NOCASE);
    """,
    # 14: blocklist strikes, trusted (approved) members, when a member joined (newcomer limits)
    """
    CREATE TABLE group_strikes (
        chat_id   INTEGER NOT NULL,
        user_id   INTEGER NOT NULL,
        count     INTEGER NOT NULL DEFAULT 0,
        ts        INTEGER NOT NULL,                 -- the latest strike
        PRIMARY KEY (chat_id, user_id)
    );
    CREATE TABLE group_approved (
        chat_id   INTEGER NOT NULL,
        user_id   INTEGER NOT NULL,
        name      TEXT NOT NULL DEFAULT '',
        by_id     INTEGER,
        ts        INTEGER NOT NULL,
        PRIMARY KEY (chat_id, user_id)
    );
    ALTER TABLE group_members ADD COLUMN joined_at INTEGER;
    """,
    # 15: global bans (from the bot and every group). (It also set every reply's buttons to "full": the message's
    # keyboard, which version 16 takes back.)
    """
    UPDATE group_replies SET align='full';
    CREATE TABLE gban_hits (                     -- groups a global ban (users.banned=2) removed someone from
        user_id   INTEGER NOT NULL,
        chat_id   INTEGER NOT NULL,
        ts        INTEGER NOT NULL,
        PRIMARY KEY (user_id, chat_id)
    );
    CREATE INDEX idx_users_banned ON users(banned) WHERE banned<>0;
    """,
    # 16: the buttons of rich messages stay inside the message again (as before version 15)
    """
    UPDATE group_replies SET align='center' WHERE align NOT IN ('center', 'right', 'left', 'none');
    """,
    # 17: GitHub notifications in groups: polled repositories, what was last seen of them, connections to groups and
    # the message each PR / issue got in each group (later events reply to it or edit it)
    """
    CREATE TABLE gh_repos (
        id              INTEGER PRIMARY KEY,        -- GitHub's id (stays the same when the repository is renamed)
        full_name       TEXT NOT NULL,
        html_url        TEXT NOT NULL DEFAULT '',
        private         INTEGER NOT NULL DEFAULT 0,
        default_branch  TEXT NOT NULL DEFAULT 'main',
        stars           INTEGER NOT NULL DEFAULT 0,
        state           TEXT NOT NULL DEFAULT '{}', -- cursors of each polled list (JSON)
        last_poll       INTEGER NOT NULL DEFAULT 0,
        last_change     INTEGER NOT NULL DEFAULT 0, -- the latest event (an idle repository is polled less often)
        last_error      TEXT NOT NULL DEFAULT '',
        added_by        INTEGER,
        added_at        INTEGER NOT NULL
    );
    CREATE TABLE gh_items (                         -- the last seen state of each PR / issue / release / branch / workflow
        repo_id  INTEGER NOT NULL REFERENCES gh_repos(id) ON DELETE CASCADE,
        kind     TEXT NOT NULL,
        key      TEXT NOT NULL,
        state    TEXT NOT NULL DEFAULT '',
        ts       INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (repo_id, kind, key)
    );
    CREATE TABLE gh_subs (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        repo_id     INTEGER NOT NULL REFERENCES gh_repos(id) ON DELETE CASCADE,
        chat_id     INTEGER NOT NULL,
        thread_id   INTEGER,                        -- a topic of a forum group (NULL = the whole group)
        conf        TEXT NOT NULL DEFAULT '{}',
        enabled     INTEGER NOT NULL DEFAULT 1,
        last_error  TEXT NOT NULL DEFAULT '',
        last_sent   INTEGER NOT NULL DEFAULT 0,
        sent_count  INTEGER NOT NULL DEFAULT 0,
        created_by  INTEGER,
        created_at  INTEGER NOT NULL
    );
    CREATE INDEX idx_gh_subs_repo ON gh_subs(repo_id);
    CREATE INDEX idx_gh_subs_chat ON gh_subs(chat_id);
    CREATE TABLE gh_msgs (
        sub_id      INTEGER NOT NULL REFERENCES gh_subs(id) ON DELETE CASCADE,
        item        TEXT NOT NULL,                  -- pr:12 / issue:5
        chat_id     INTEGER NOT NULL,
        message_id  INTEGER NOT NULL,
        ts          INTEGER NOT NULL,
        PRIMARY KEY (sub_id, item)
    );
    CREATE INDEX idx_gh_msgs_chat ON gh_msgs(chat_id);
    """,
    # 🔔 reminders of conversations an admin put off, 📜 settings history (undo), ⭐️ which panel screens each admin uses
    """
    CREATE TABLE ticket_snooze (
        ticket_id   INTEGER NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
        admin_id    INTEGER NOT NULL,
        due         INTEGER NOT NULL,
        PRIMARY KEY (ticket_id, admin_id)
    );
    CREATE INDEX idx_ticket_snooze_due ON ticket_snooze(due);
    CREATE TABLE setting_history (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        scope       TEXT NOT NULL,                  -- 'bot' or 'g:<chat id>'
        old         TEXT NOT NULL,                  -- JSON {key: value before}
        new         TEXT NOT NULL,                  -- JSON {key: value after}
        by          INTEGER,
        ts          INTEGER NOT NULL,
        undone      INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX idx_setting_history_scope ON setting_history(scope, id);
    CREATE TABLE admin_usage (
        user_id     INTEGER NOT NULL,
        key         TEXT NOT NULL,                  -- the screen's callback
        day         INTEGER NOT NULL,               -- days since the epoch
        n           INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (user_id, key, day)
    );
    """,
    # ---- 19: AI answers from project docs (connections, models, doc sections, usage, answer tracking) ----------------
    """
    CREATE TABLE ai_conns (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        provider    TEXT NOT NULL,
        title       TEXT NOT NULL DEFAULT '',
        base_url    TEXT NOT NULL DEFAULT '',
        key_enc     TEXT NOT NULL DEFAULT '',
        key_hint    TEXT NOT NULL DEFAULT '',
        opts        TEXT NOT NULL DEFAULT '{}',
        status      TEXT NOT NULL DEFAULT '',
        last_error  TEXT NOT NULL DEFAULT '',
        checked_at  INTEGER NOT NULL DEFAULT 0,
        created_at  INTEGER NOT NULL
    );
    CREATE TABLE ai_models (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        conn_id     INTEGER NOT NULL REFERENCES ai_conns(id) ON DELETE CASCADE,
        model       TEXT NOT NULL,
        label       TEXT NOT NULL DEFAULT '',
        price_in    REAL,
        price_out   REAL,
        recommended INTEGER NOT NULL DEFAULT 0,
        UNIQUE (conn_id, model)
    );
    CREATE TABLE ai_sections (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        path        TEXT NOT NULL,
        blob_sha    TEXT NOT NULL,
        anchor      TEXT NOT NULL DEFAULT '',
        title       TEXT NOT NULL,
        body        TEXT NOT NULL,
        url         TEXT NOT NULL,
        tokens      INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX idx_ai_sections_path ON ai_sections(path);
    CREATE TABLE ai_usage (
        day         INTEGER NOT NULL,
        chat_id     INTEGER NOT NULL,
        user_id     INTEGER NOT NULL,
        model_id    INTEGER,
        questions   INTEGER NOT NULL DEFAULT 0,
        tok_in      INTEGER NOT NULL DEFAULT 0,
        tok_out     INTEGER NOT NULL DEFAULT 0,
        cost_micro  INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (day, chat_id, user_id, model_id)
    );
    CREATE TABLE ai_answers (
        chat_id     INTEGER NOT NULL,
        message_id  INTEGER NOT NULL,
        ts          INTEGER NOT NULL,
        PRIMARY KEY (chat_id, message_id)
    );
    """,
    # ---- 20: Move rebuildable AI docs/code index out of the main bot DB into its own cache DB (ai_index.db) --------
    """
    DROP TABLE IF EXISTS ai_sections_fts;
    DROP TABLE IF EXISTS ai_sections;
    """,
    # ---- 21: AI knowledge notes (admin corrections / FAQ), question log + feedback, evals, support hand-off -------
    """
    CREATE TABLE ai_notes (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        source      TEXT NOT NULL DEFAULT '',       -- '' = every group, 'g<chat_id>' = that group's own docs
        question    TEXT NOT NULL,
        answer      TEXT NOT NULL,
        origin      TEXT NOT NULL DEFAULT '',       -- 'teach' | 'ticket:<id>' | 'log:<id>' | 'panel'
        created_by  INTEGER,
        created_at  INTEGER NOT NULL
    );
    CREATE TABLE ai_log (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        ts          INTEGER NOT NULL,
        chat_id     INTEGER NOT NULL,
        user_id     INTEGER NOT NULL,
        message_id  INTEGER,                        -- the bot's answer message (for reactions / /teach)
        question    TEXT NOT NULL,
        answer      TEXT NOT NULL DEFAULT '',
        found       INTEGER NOT NULL DEFAULT 0,
        model       TEXT NOT NULL DEFAULT '',
        ms          INTEGER NOT NULL DEFAULT 0,
        tok_in      INTEGER NOT NULL DEFAULT 0,
        tok_out     INTEGER NOT NULL DEFAULT 0,
        cost_micro  INTEGER NOT NULL DEFAULT 0,
        trace       TEXT NOT NULL DEFAULT '[]',     -- tool steps (SEARCH / READ_FILE) as JSON
        sections    TEXT NOT NULL DEFAULT '[]',     -- section titles shown to the model
        error       TEXT NOT NULL DEFAULT '',
        cached      INTEGER NOT NULL DEFAULT 0,
        up          INTEGER NOT NULL DEFAULT 0,
        down        INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX idx_ai_log_msg ON ai_log(chat_id, message_id);
    CREATE TABLE ai_evals (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        question    TEXT NOT NULL,
        keywords    TEXT NOT NULL DEFAULT ''        -- comma separated, all must appear in the answer
    );
    CREATE TABLE ai_handoff (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id     INTEGER NOT NULL,
        chat_id     INTEGER NOT NULL,
        question    TEXT NOT NULL,
        ts          INTEGER NOT NULL
    );
    ALTER TABLE ai_answers ADD COLUMN asker INTEGER NOT NULL DEFAULT 0;
    """,
    # ---- 22: AI log: model calls per question and prompt-cache reads ----------------------------------------------
    """
    ALTER TABLE ai_log ADD COLUMN rounds INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE ai_log ADD COLUMN cache_read INTEGER NOT NULL DEFAULT 0;
    """,
    # ---- 23: "مادر" (mother) is an everyday word that version 11 put into every group's blocklist: taken out again.
    #          The cards of a conversation are looked up by (kind, ticket_id) ----
    """
    DELETE FROM group_blocklist WHERE word='مادر';
    CREATE INDEX idx_tracked_ticket ON tracked(kind, ticket_id);
    """,
    # ---- 24: ready reasons for closing a conversation with one tap ------------------------------------------------
    """
    CREATE TABLE close_reasons (
        id      INTEGER PRIMARY KEY AUTOINCREMENT,
        title   TEXT NOT NULL,                      -- the button
        body    TEXT NOT NULL,                      -- what the user is told (HTML)
        kind    TEXT NOT NULL DEFAULT 'solved',     -- solved | rejected
        sort    INTEGER NOT NULL DEFAULT 0
    );
    INSERT INTO close_reasons(title, body, kind, sort) VALUES
        ('❌ غیر مرتبط با پروژه های کلاک', 'غیر مرتبط با پروژه های کلاک', 'rejected', 10),
        ('✅ مشکل حل شد', 'مشکل حل شد', 'solved', 20);
    """,
    # ---- 25: group admins with limited rights, made with /promote -------------------------------------------------
    """
    CREATE TABLE group_mods (
        chat_id   INTEGER NOT NULL,
        user_id   INTEGER NOT NULL,
        name      TEXT NOT NULL DEFAULT '',
        perms     TEXT NOT NULL,                  -- what they may do (MOD_PERMS), comma separated
        by_id     INTEGER,
        ts        INTEGER NOT NULL,
        PRIMARY KEY (chat_id, user_id)
    );
    """,
]

# Schema for the separate rebuildable AI documentation/code search cache (`ai_index.db`), kept outside the main bot DB
# so backups and everyday bot operations stay tiny and fast even for large repositories.
AI_INDEX_MIGRATIONS: list[str] = [
    """
    CREATE TABLE ai_sections (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        path        TEXT NOT NULL,
        blob_sha    TEXT NOT NULL,
        anchor      TEXT NOT NULL DEFAULT '',
        title       TEXT NOT NULL,
        body        TEXT NOT NULL,
        url         TEXT NOT NULL,
        tokens      INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX idx_ai_sections_path ON ai_sections(path);
    """,
    # 2: per-group sources, optional embedding vectors, answer cache
    """
    ALTER TABLE ai_sections ADD COLUMN source TEXT NOT NULL DEFAULT '';
    CREATE INDEX idx_ai_sections_source ON ai_sections(source, path);
    CREATE TABLE ai_vectors (
        section_id  INTEGER PRIMARY KEY,
        model       TEXT NOT NULL,
        vec         BLOB NOT NULL
    );
    CREATE TABLE ai_cache (
        key         TEXT PRIMARY KEY,
        source      TEXT NOT NULL DEFAULT '',
        ts          INTEGER NOT NULL,
        payload     TEXT NOT NULL
    );
    """,
    # 3: project brief (per-file summaries + the brief built from them)
    """
    CREATE TABLE ai_file_summaries (
        source      TEXT NOT NULL,
        path        TEXT NOT NULL,
        sha         TEXT NOT NULL,
        summary     TEXT NOT NULL,
        ts          INTEGER NOT NULL,
        PRIMARY KEY (source, path)
    );
    CREATE TABLE ai_brief (
        source      TEXT PRIMARY KEY,
        text        TEXT NOT NULL,
        ts          INTEGER NOT NULL
    );
    """,
]
