#!/usr/bin/env python3
"""Safely normalize and apply Anon_backup.tar.gz to VampireMusic's MongoDB database.

Reads the mongodump archive directly in memory (no extraction to disk, no
mongorestore required) and maps only collections compatible with VampireMusic.

Usage:
  # Preview what would be applied (default, does not connect to MongoDB):
  python3 scripts/apply_anon_backup.py

  # Apply safe defaults to MONGO_DB_URI (from env or .env):
  python3 scripts/apply_anon_backup.py --apply

  # Optional flags:
  #   --archive PATH            Path to backup tarball (default: Anon_backup.tar.gz)
  #   --db NAME                 Target MongoDB database name (default: Anon)
  #   --uri URI                 Override MONGO_DB_URI
  #   --only-tgusersdb          Only import tgusersdb (skip merging legacy `users`)
  #   --include-inactive-chats  Also import chats marked active=False
  #   --include-legacy-lang     Also import supported langs from legacy `lang`
  #   --include-sudoers         Merge backup sudoers (deduped ints; keeps OWNER_ID)
  #   --enable-maintenance      Also import on_off=1 (maintenance mode ON)
  #   --prefer-autoplay-on      When a chat conflicts in autoplay, treat it as ON
"""

from __future__ import annotations

import argparse
import os
import sys
import tarfile
from pathlib import Path
from typing import Any

import bson

DEFAULT_ARCHIVE = Path(__file__).resolve().parent.parent / "Anon_backup.tar.gz"
DEFAULT_DB = "Anon"
SUPPORTED_LANGS = {"ar", "en", "hi", "pa"}
AUTH_REQUIRED_KEYS = {"auth_user_id", "auth_name", "admin_id", "admin_name"}


def is_strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def load_dotenv_fallback(env_path: Path) -> None:
    if not env_path.is_file():
        return
    try:
        from dotenv import load_dotenv  # type: ignore

        load_dotenv(env_path)
        return
    except ImportError:
        pass

    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        os.environ.setdefault(key, val)


def read_archive_collections(archive_path: Path, source_db: str = "Anon") -> dict[str, list[dict[str, Any]]]:
    if not archive_path.is_file():
        raise FileNotFoundError(f"Backup archive not found: {archive_path}")

    prefix = f"mongo_backup/{source_db}/"
    collections: dict[str, list[dict[str, Any]]] = {}

    with tarfile.open(archive_path, "r:gz") as tf:
        for member in tf.getmembers():
            if not member.isfile():
                continue
            name = member.name.lstrip("./")
            if not name.startswith(prefix) or not name.endswith(".bson"):
                continue
            col_name = name[len(prefix) : -5]
            if "/" in col_name:
                continue
            fh = tf.extractfile(member)
            if fh is None:
                continue
            raw = fh.read()
            collections[col_name] = bson.decode_all(raw) if raw else []

    return collections


def build_migration_plan(
    cols: dict[str, list[dict[str, Any]]],
    *,
    merge_users: bool = True,
    include_inactive_chats: bool = False,
    include_legacy_lang: bool = False,
    include_sudoers: bool = False,
    enable_maintenance: bool = False,
    prefer_autoplay_on: bool = False,
    owner_id: int | None = None,
) -> tuple[dict[str, Any], list[str]]:
    notes: list[str] = []

    # 1. chats -> chats ({chat_id: <negative int>})
    chat_ids: set[int] = set()
    skipped_inactive = 0
    skipped_non_group = 0
    for doc in cols.get("chats", []):
        cid = doc.get("chat_id") if is_strict_int(doc.get("chat_id")) else doc.get("_id")
        if not is_strict_int(cid) or cid >= 0:
            skipped_non_group += 1
            continue
        if doc.get("active") is False and not include_inactive_chats:
            skipped_inactive += 1
            continue
        chat_ids.add(int(cid))
    if skipped_non_group:
        notes.append(f"chats: skipped {skipped_non_group} non-group (positive/invalid) entry(s)")
    if skipped_inactive:
        notes.append(f"chats: skipped {skipped_inactive} inactive (active=False) entry(s)")

    # 2. tgusersdb (+ optional users) -> tgusersdb ({user_id: <positive int>})
    user_ids: set[int] = set()
    for doc in cols.get("tgusersdb", []):
        uid = doc.get("user_id")
        if is_strict_int(uid) and uid > 0:
            user_ids.add(int(uid))
    tg_only_count = len(user_ids)
    if merge_users:
        for doc in cols.get("users", []):
            uid = doc.get("_id")
            if is_strict_int(uid) and uid > 0:
                user_ids.add(int(uid))
        notes.append(
            f"tgusersdb: {tg_only_count} from tgusersdb + merged `users` -> {len(user_ids)} unique user(s)"
        )

    # 3. assistants -> assistants ({chat_id: <int>, assistant: <int 1..5>})
    assistants_map: dict[int, int] = {}
    for doc in cols.get("assistants", []):
        cid = doc.get("chat_id")
        num = doc.get("assistant")
        if is_strict_int(cid) and is_strict_int(num) and 1 <= num <= 5:
            assistants_map[int(cid)] = int(num)

    # 4. authuser -> authuser ({chat_id: <int>, notes: {token: {auth_user_id, auth_name, admin_id, admin_name}}})
    authuser_map: dict[int, dict[str, dict[str, Any]]] = {}
    authuser_skipped = 0
    for doc in cols.get("authuser", []):
        cid = doc.get("chat_id")
        raw_notes = doc.get("notes")
        if not is_strict_int(cid) or not isinstance(raw_notes, dict):
            continue
        clean_notes: dict[str, dict[str, Any]] = {}
        for token, entry in raw_notes.items():
            if (
                isinstance(token, str)
                and isinstance(entry, dict)
                and AUTH_REQUIRED_KEYS.issubset(entry.keys())
                and is_strict_int(entry["auth_user_id"])
                and is_strict_int(entry["admin_id"])
            ):
                clean_notes[token] = entry
            else:
                authuser_skipped += 1
        if clean_notes:
            authuser_map.setdefault(int(cid), {}).update(clean_notes)
    if authuser_skipped:
        notes.append(f"authuser: skipped {authuser_skipped} malformed entry(s)")

    # 5. cplaymode -> cplaymode ({chat_id: <int>, mode: <int>})
    cplaymode_map: dict[int, int] = {}
    for doc in cols.get("cplaymode", []):
        cid = doc.get("chat_id")
        mode = doc.get("mode")
        if is_strict_int(cid) and is_strict_int(mode):
            cplaymode_map[int(cid)] = int(mode)

    # 6. gban -> gban ({user_id: <positive int>})
    gban_ids: set[int] = {
        int(doc["user_id"])
        for doc in cols.get("gban", [])
        if is_strict_int(doc.get("user_id")) and doc["user_id"] > 0
    }

    # 7. blockedusers -> blockedusers ({user_id: <positive int>})
    blocked_ids: set[int] = {
        int(doc["user_id"])
        for doc in cols.get("blockedusers", [])
        if is_strict_int(doc.get("user_id")) and doc["user_id"] > 0
    }

    # 8. language (+ optional legacy lang) -> language ({chat_id: <int>, lang: <supported code>})
    lang_map: dict[int, str] = {}
    skipped_langs: list[tuple[int, str]] = []
    if include_legacy_lang:
        for doc in cols.get("lang", []):
            cid = doc.get("_id")
            code = doc.get("lang")
            if is_strict_int(cid) and isinstance(code, str):
                if code in SUPPORTED_LANGS:
                    lang_map[int(cid)] = code
                else:
                    skipped_langs.append((int(cid), code))
    for doc in cols.get("language", []):
        cid = doc.get("chat_id")
        code = doc.get("lang")
        if is_strict_int(cid) and isinstance(code, str):
            if code in SUPPORTED_LANGS:
                lang_map[int(cid)] = code
            else:
                skipped_langs.append((int(cid), code))
    if skipped_langs:
        notes.append(f"language: skipped unsupported language entries: {skipped_langs}")

    # 9. autoplay -> autoplaymode ({chat_id: <int>})
    autoplay_enabled: set[int] = set()
    autoplay_disabled: set[int] = set()
    for doc in cols.get("autoplay", []):
        cid = doc.get("chat_id") if is_strict_int(doc.get("chat_id")) else doc.get("_id")
        if not is_strict_int(cid) or cid >= 0:
            continue
        if doc.get("enabled") is True:
            autoplay_enabled.add(int(cid))
        else:
            autoplay_disabled.add(int(cid))
    conflicts = sorted(autoplay_enabled & autoplay_disabled)
    if conflicts:
        choice = "ON" if prefer_autoplay_on else "OFF"
        notes.append(f"autoplaymode: conflict on {conflicts} -> resolved to {choice}")
    if prefer_autoplay_on:
        autoplay_ids = autoplay_enabled
    else:
        autoplay_ids = autoplay_enabled - autoplay_disabled

    # 10. onoffper -> onoffper ({on_off: <int>})
    onoff_flags: set[int] = set()
    for doc in cols.get("onoffper", []):
        flag = doc.get("on_off")
        if not is_strict_int(flag):
            continue
        if flag == 1 and not enable_maintenance:
            notes.append("onoffper: skipped on_off=1 (maintenance mode ON) for safety")
            continue
        onoff_flags.add(int(flag))

    # 11. sudoers -> sudoers ({sudo: "sudo", sudoers: [int, ...]})
    sudoer_ids: list[int] = []
    if include_sudoers:
        dedup: set[int] = set()
        for doc in cols.get("sudoers", []):
            raw_list = doc.get("sudoers")
            if isinstance(raw_list, list):
                for item in raw_list:
                    if is_strict_int(item) and item > 0:
                        dedup.add(int(item))
                    elif isinstance(item, str) and item.isdigit():
                        dedup.add(int(item))
        if owner_id and owner_id > 0:
            dedup.add(int(owner_id))
        sudoer_ids = sorted(dedup)
        notes.append(f"sudoers: normalized {len(sudoer_ids)} unique integer sudoer ID(s)")
    else:
        notes.append("sudoers: skipped by default (pass --include-sudoers to merge)")

    plan = {
        "chats": sorted(chat_ids),
        "tgusersdb": sorted(user_ids),
        "assistants": assistants_map,
        "authuser": authuser_map,
        "cplaymode": cplaymode_map,
        "gban": sorted(gban_ids),
        "blockedusers": sorted(blocked_ids),
        "language": lang_map,
        "autoplaymode": sorted(autoplay_ids),
        "onoffper": sorted(onoff_flags),
        "sudoers": sudoer_ids,
    }
    return plan, notes


def print_summary(plan: dict[str, Any], notes: list[str], archive_cols: int) -> None:
    print(f"Source archive collections found: {archive_cols}")
    print("\nMigration plan (VampireMusic target collections):")
    print(f"  chats         : {len(plan['chats'])}")
    print(f"  tgusersdb     : {len(plan['tgusersdb'])}")
    print(f"  assistants    : {len(plan['assistants'])}")
    total_auth_entries = sum(len(v) for v in plan["authuser"].values())
    print(f"  authuser      : {len(plan['authuser'])} chats ({total_auth_entries} entries)")
    print(f"  cplaymode     : {len(plan['cplaymode'])}")
    print(f"  gban          : {len(plan['gban'])}")
    print(f"  blockedusers  : {len(plan['blockedusers'])}")
    print(f"  language      : {len(plan['language'])}")
    print(f"  autoplaymode  : {len(plan['autoplaymode'])}")
    print(f"  onoffper      : {plan['onoffper']}")
    print(f"  sudoers       : {len(plan['sudoers'])} (merged only when --include-sudoers)")
    if notes:
        print("\nNotes:")
        for note in notes:
            print(f"  - {note}")


def apply_plan(uri: str, db_name: str, plan: dict[str, Any], include_sudoers: bool) -> None:
    from pymongo import MongoClient, UpdateOne

    client = MongoClient(uri, serverSelectionTimeoutMS=10000)
    try:
        client.admin.command("ping")
    except Exception as exc:
        raise SystemExit(f"Failed to connect/ping MongoDB: {exc}") from exc

    db = client[db_name]

    if plan["chats"]:
        db.chats.bulk_write(
            [UpdateOne({"chat_id": cid}, {"$setOnInsert": {"chat_id": cid}}, upsert=True) for cid in plan["chats"]],
            ordered=False,
        )

    if plan["tgusersdb"]:
        db.tgusersdb.bulk_write(
            [UpdateOne({"user_id": uid}, {"$setOnInsert": {"user_id": uid}}, upsert=True) for uid in plan["tgusersdb"]],
            ordered=False,
        )

    if plan["assistants"]:
        db.assistants.bulk_write(
            [
                UpdateOne({"chat_id": cid}, {"$setOnInsert": {"chat_id": cid, "assistant": num}}, upsert=True)
                for cid, num in plan["assistants"].items()
            ],
            ordered=False,
        )

    for cid, new_notes in plan["authuser"].items():
        existing = db.authuser.find_one({"chat_id": cid}) or {}
        merged_notes = dict(new_notes)
        merged_notes.update(existing.get("notes") or {})
        db.authuser.update_one({"chat_id": cid}, {"$set": {"chat_id": cid, "notes": merged_notes}}, upsert=True)

    if plan["cplaymode"]:
        db.cplaymode.bulk_write(
            [
                UpdateOne({"chat_id": cid}, {"$setOnInsert": {"chat_id": cid, "mode": mode}}, upsert=True)
                for cid, mode in plan["cplaymode"].items()
            ],
            ordered=False,
        )

    if plan["gban"]:
        db.gban.bulk_write(
            [UpdateOne({"user_id": uid}, {"$setOnInsert": {"user_id": uid}}, upsert=True) for uid in plan["gban"]],
            ordered=False,
        )

    if plan["blockedusers"]:
        db.blockedusers.bulk_write(
            [
                UpdateOne({"user_id": uid}, {"$setOnInsert": {"user_id": uid}}, upsert=True)
                for uid in plan["blockedusers"]
            ],
            ordered=False,
        )

    if plan["language"]:
        db.language.bulk_write(
            [
                UpdateOne({"chat_id": cid}, {"$setOnInsert": {"chat_id": cid, "lang": code}}, upsert=True)
                for cid, code in plan["language"].items()
            ],
            ordered=False,
        )

    if plan["autoplaymode"]:
        db.autoplaymode.bulk_write(
            [
                UpdateOne({"chat_id": cid}, {"$setOnInsert": {"chat_id": cid}}, upsert=True)
                for cid in plan["autoplaymode"]
            ],
            ordered=False,
        )

    if plan["onoffper"]:
        db.onoffper.bulk_write(
            [UpdateOne({"on_off": flag}, {"$setOnInsert": {"on_off": flag}}, upsert=True) for flag in plan["onoffper"]],
            ordered=False,
        )

    if include_sudoers and plan["sudoers"]:
        existing = db.sudoers.find_one({"sudo": "sudo"}) or {}
        existing_ids: set[int] = set()
        for item in existing.get("sudoers") or []:
            if is_strict_int(item) and item > 0:
                existing_ids.add(int(item))
            elif isinstance(item, str) and item.isdigit():
                existing_ids.add(int(item))
        merged = sorted(existing_ids | set(plan["sudoers"]))
        db.sudoers.update_one({"sudo": "sudo"}, {"$set": {"sudo": "sudo", "sudoers": merged}}, upsert=True)

    print(f"\nSuccessfully applied migration to MongoDB database '{db_name}'.")


def main() -> int:
    parser = argparse.ArgumentParser(description="Apply Anon_backup.tar.gz to VampireMusic's MongoDB.")
    parser.add_argument("--archive", type=Path, default=DEFAULT_ARCHIVE, help="Path to Anon_backup.tar.gz")
    parser.add_argument("--db", default=DEFAULT_DB, help="Target MongoDB database name (default: Anon)")
    parser.add_argument("--uri", default=None, help="MongoDB URI (defaults to MONGO_DB_URI env/.env)")
    parser.add_argument("--apply", action="store_true", help="Write changes to MongoDB (otherwise dry-run)")
    parser.add_argument("--only-tgusersdb", action="store_true", help="Do not merge legacy `users` into tgusersdb")
    parser.add_argument("--include-inactive-chats", action="store_true", help="Include chats with active=False")
    parser.add_argument("--include-legacy-lang", action="store_true", help="Include supported entries from `lang`")
    parser.add_argument("--include-sudoers", action="store_true", help="Merge backup sudoers (deduped ints)")
    parser.add_argument("--enable-maintenance", action="store_true", help="Include on_off=1 (maintenance mode ON)")
    parser.add_argument("--prefer-autoplay-on", action="store_true", help="Resolve autoplay conflicts to ON")
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parent.parent
    load_dotenv_fallback(repo_root / ".env")

    owner_env = os.getenv("OWNER_ID", "").strip()
    owner_id = int(owner_env) if owner_env.isdigit() else None

    cols = read_archive_collections(args.archive)
    plan, notes = build_migration_plan(
        cols,
        merge_users=not args.only_tgusersdb,
        include_inactive_chats=args.include_inactive_chats,
        include_legacy_lang=args.include_legacy_lang,
        include_sudoers=args.include_sudoers,
        enable_maintenance=args.enable_maintenance,
        prefer_autoplay_on=args.prefer_autoplay_on,
        owner_id=owner_id,
    )
    print_summary(plan, notes, archive_cols=len(cols))

    if not args.apply:
        print("\nDry-run complete (no database writes performed). Pass --apply with MONGO_DB_URI set to write.")
        return 0

    uri = args.uri or os.getenv("MONGO_DB_URI")
    if not uri:
        print("\nERROR: MONGO_DB_URI is not set. Add it to .env or pass --uri <mongodb-uri>.", file=sys.stderr)
        return 1

    apply_plan(uri, args.db, plan, include_sudoers=args.include_sudoers)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
