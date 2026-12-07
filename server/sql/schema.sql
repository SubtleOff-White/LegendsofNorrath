-- Legends of Norrath server schema (MariaDB).  Own database (default `lon`),
-- so it can live on the same MariaDB as an EQEmu server.  The server applies
-- this file at startup; every statement must be safe to run again.

CREATE TABLE IF NOT EXISTS schema_version (
    version INT NOT NULL PRIMARY KEY
);
INSERT IGNORE INTO schema_version VALUES (1);

-- One row per player.  id is the accountID the client sees.
CREATE TABLE IF NOT EXISTS accounts (
    id               INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    name             VARCHAR(64)  NOT NULL UNIQUE,
    password_salt    CHAR(32)     NULL,             -- NULL: no password set yet
    password_hash    CHAR(64)     NULL,             -- SHA2(salt || password, 256), hex
    gender           TINYINT      NOT NULL DEFAULT 0,
    eqemu_account_id INT UNSIGNED NULL,             -- link to an EQEmu account (later)
    created          TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_login       TIMESTAMP    NULL
) AUTO_INCREMENT = 1001;
-- Guest accounts (name "guest" at login -> GuestN, flag ConventionGuest):
-- temporary, deleted when the guest disconnects and at server start.
ALTER TABLE accounts ADD COLUMN IF NOT EXISTS is_guest TINYINT NOT NULL DEFAULT 0;

-- The account PropertySet (sent in IntroduceAccount, updated by the
-- client's SetPreferences deltas): one row per key, the value as the raw
-- serialized ValueData, so value types we can't decode survive.
CREATE TABLE IF NOT EXISTS account_properties (
    account_id INT UNSIGNED NOT NULL,
    prop_key   INT          NOT NULL,
    value      BLOB         NOT NULL,
    PRIMARY KEY (account_id, prop_key),
    FOREIGN KEY (account_id) REFERENCES accounts (id) ON DELETE CASCADE
);

-- Decks saved in the Deck Builder (DeckCommand_AddOnlineDeck): the
-- serialized EQDeck, keyed by its DeckID.  The four starters come from the
-- client's data/decks/ and aren't stored.
CREATE TABLE IF NOT EXISTS decks (
    account_id INT UNSIGNED NOT NULL,
    deck_id    VARCHAR(255) NOT NULL,
    data       MEDIUMBLOB   NOT NULL,
    format     INT          NULL,                   -- 70001 = Standard
    updated    TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (account_id, deck_id),
    FOREIGN KEY (account_id) REFERENCES accounts (id) ON DELETE CASCADE
);

-- Changes to an account's collection on top of the shared base collection
-- (default.cln, every card x4): change 1 = instance added (reward, opened
-- product), 2 = instance removed (product opened).  The collection's
-- modification ID is 1 + the number of rows.
CREATE TABLE IF NOT EXISTS collection_changes (
    seq        BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    account_id INT UNSIGNED NOT NULL,
    change_type TINYINT     NOT NULL,
    archetype  INT          NOT NULL,
    sub_id     INT          NOT NULL,
    serial     INT          NOT NULL,
    source     VARCHAR(64)  NULL,
    created    TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP,
    KEY (account_id),
    FOREIGN KEY (account_id) REFERENCES accounts (id) ON DELETE CASCADE
);

-- Scenario rewards already granted ("Script/archetype/difficulty"), so a
-- scenario pays out once.
CREATE TABLE IF NOT EXISTS rewards_granted (
    account_id INT UNSIGNED NOT NULL,
    reward_key VARCHAR(128) NOT NULL,
    archetype  INT          NOT NULL,
    sub_id     INT          NOT NULL,
    serial     INT          NOT NULL,
    PRIMARY KEY (account_id, reward_key),
    FOREIGN KEY (account_id) REFERENCES accounts (id) ON DELETE CASCADE
);

-- Scenario reward cards (game data, not per account): filled by
-- tools/gen_gamedata.py from the client's campaign.dat.  One row per option;
-- archetypes = the avatar archetype codes (70001 Fighter .. 70005 Scout)
-- that get this option; the first option is the fallback.
CREATE TABLE IF NOT EXISTS scenario_rewards (
    script     VARCHAR(128) NOT NULL,          -- scenario script name
    opt        INT          NOT NULL,
    card       INT          NOT NULL,          -- archetype ID (Hard = card + 300000, the foil)
    archetypes VARCHAR(64)  NOT NULL,          -- comma-separated
    title      VARCHAR(255) NOT NULL,
    lower_too  TINYINT      NOT NULL DEFAULT 0,  -- description says lower difficulties pay too (the client sends those itself)
    PRIMARY KEY (script, opt)
);

-- Openable products (game data, from tools/gen_gamedata.py): kind 'deck'
-- opens into data/decks/<archetype>.eqd, 'booster' is rolled from
-- booster_pool, 'unknown' can't be opened (contents not known).
CREATE TABLE IF NOT EXISTS products (
    archetype INT          NOT NULL PRIMARY KEY,
    name      VARCHAR(255) NOT NULL,
    set_no    INT          NULL,                -- card property 73
    kind      VARCHAR(16)  NOT NULL
);

-- Base printings boosters roll from, per set (card property 73) and rarity
-- (76: 70035 common, 70036 uncommon, 70037 rare; loot 70042/70044 EQ,
-- 70043/70045 EQII).
CREATE TABLE IF NOT EXISTS booster_pool (
    set_no INT NOT NULL,
    rarity INT NOT NULL,
    card   INT NOT NULL,
    PRIMARY KEY (set_no, rarity, card)
);

-- One-time login tickets for --sessionID= logins (LoginCommand_SendSessionID).
-- Issued by `lon_server --issue-ticket=NAME`, by a launcher over the control
-- port (game servers), or by anything else with access to this database
-- (an EQEmu hand-over: INSERT a random ticket with an expiry).  A ticket logs
-- in account_name once, before expires_at; LON_TICKETS=0 accepts any session
-- ID instead (development).
CREATE TABLE IF NOT EXISTS login_tickets (
    ticket       VARCHAR(64)  NOT NULL PRIMARY KEY,
    account_name VARCHAR(64)  NOT NULL,
    issuer       VARCHAR(32)  NULL,
    created      TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP,
    expires_at   TIMESTAMP    NOT NULL,
    used_at      TIMESTAMP    NULL
);
