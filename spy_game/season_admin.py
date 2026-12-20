"""Local operator commands for S1 → S2. Never creates or migrates the game DB."""

import argparse
import sqlite3
import sys
from contextlib import closing
from datetime import date, datetime, time
from pathlib import Path

from time_utils import MOSCOW, moscow_iso, moscow_now

from . import auto_transition, season_announcement, season_observation, seasons
from .auto_transition import backup as _backup, open_db as _open


def _start(value):
    day = date.fromisoformat(value)
    if day.isoformat() != value or day.weekday() != 0:
        raise argparse.ArgumentTypeError("Укажите понедельник в формате YYYY-MM-DD")
    return datetime.combine(day, time.min, tzinfo=MOSCOW)


def _arguments(argv):
    parser = argparse.ArgumentParser(
        description="Смена сезона Spy Clicker. Все сроки указаны по Москве."
    )
    parser.add_argument("--db", type=Path, required=True, help="Существующий файл игровой SQLite")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status", help="Проверить даты, число профилей и открытые обязательства")
    commands.add_parser("podium", help="Показать публичные итоги S1")
    commands.add_parser("announcement", help="Вывести патчноут с именами призёров из архива S1")
    schedule = commands.add_parser("schedule", help="Назначить автоматическую смену сезона")
    schedule.add_argument("--start", type=_start, required=True, metavar="YYYY-MM-DD")
    schedule.add_argument(
        "--backup-dir", type=Path, required=True, help="Существующий каталог резервных копий"
    )
    post = commands.add_parser(
        "recover-post", help="Сверить неподтверждённую отправку с историей чата"
    )
    post.add_argument("--chat", type=int, required=True)
    post.add_argument("--week", type=int, choices=range(1, 8), required=True)
    recovery = post.add_mutually_exclusive_group(required=True)
    recovery.add_argument("--message-id", type=int)
    recovery.add_argument("--absent", action="store_true")
    commands.add_parser("cancel", help="Отменить план или паузу до фиксации итогов")
    drain = commands.add_parser("drain", help="Остановить новые события и дуэли")
    warning = "Перед фиксацией остановите бота и другие процессы записи в игровую БД."
    freeze = commands.add_parser("freeze", help=warning, description=warning)
    for subcommand in (schedule, freeze):
        subcommand.add_argument(
            "--reset-economy",
            action="store_true",
            help="Сбросить агентов, службу, репутацию и предметы после копии и фиксации S1",
        )
    for subcommand in (drain, freeze):
        subcommand.add_argument("--start", required=True, type=_start, metavar="YYYY-MM-DD")
    freeze.add_argument(
        "--backup", required=True, type=Path, help="Новый файл для проверенной резервной копии"
    )
    return parser.parse_args(argv)


def _status(conn, season):
    phase = "S1"
    if season:
        phase = "Пауза перед фиксацией S1"
        if season["frozen_at"]:
            phase = "Ожидаем старта S2"
            if season["closed_at"]:
                phase = "S2 завершён"
            elif week := seasons.active_week(conn, moscow_now()):
                phase = f"S2 · неделя {week}/6"
            elif moscow_iso(moscow_now()) >= season["end_at"]:
                phase = "S2 · идёт расчёт"
        phase += (
            f"\nСтарт S2 {season['start_at']}\nФиксация S1 {season['frozen_at'] or 'ожидается'}"
        )
    scheduled = auto_transition.plan(conn)
    if season and season["economy_reset_at"]:
        phase += f"\nЭкономика сброшена · {season['economy_reset_at']}"
    elif scheduled and scheduled["reset_economy"]:
        phase += "\nЗапланирован сброс экономики после копии и фиксации S1"
    elif scheduled or season:
        phase += "\nБез сброса экономики"
    if scheduled:
        if scheduled["backup_path"]:
            phase += f"\nКопия перед фиксацией {scheduled['backup_path']}"
        else:
            phase += (
                f"\nАвтоматический переход · пауза {scheduled['drain_at']}"
                f"\nФиксация с {scheduled['freeze_at']} · старт {scheduled['start_at']}"
                f"\nКаталог копий {scheduled['backup_dir']}"
            )
            phase += f"\nПланировщик прочитал план · {scheduled['first_seen_at'] or 'ожидается'}"
            if moscow_iso(moscow_now()) >= scheduled["start_at"]:
                phase += "\nСрок пропущен. Проверьте обязательства и перенесите переход."
    players = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    archived = conn.execute("SELECT COUNT(*) FROM season_standings WHERE season_id=1").fetchone()[0]
    pending = ", ".join(f"{key}={value}" for key, value in seasons.blockers(conn).items())
    return f"{phase}\nПрофилей {players} · в архиве S1 {archived}\nОткрытые обязательства — {pending or 'нет'}"


def _run(conn, args):
    season = seasons.schedule(conn)
    if args.command == "schedule":
        auto_transition.schedule(
            conn,
            args.db,
            args.start,
            args.backup_dir,
            moscow_now(),
            reset_economy=args.reset_economy,
        )
        return _status(conn, season)
    if args.command == "status":
        pending = "".join(
            f"\nПроверьте отправку · чат {chat} · неделя {week} · {kind}"
            for chat, week, kind in conn.execute(
                """SELECT chat_id,week,CASE WHEN week=1 AND announcement_id IS NULL
                   THEN 'патчноут' ELSE 'карточка' END FROM season_posts WHERE sending=1"""
            )
        )
        return (
            _status(conn, season) + season_observation.report(conn, season, moscow_now()) + pending
        )
    if args.command == "recover-post":
        if not args.absent and args.message_id <= 0:
            raise ValueError("Укажите положительный номер сообщения")
        now = moscow_iso(moscow_now())
        result = conn.execute(
            """UPDATE season_posts SET
               announcement_id=CASE WHEN week=1 AND announcement_id IS NULL THEN ? ELSE announcement_id END,
               message_id=CASE WHEN week=1 AND announcement_id IS NULL THEN NULL ELSE ? END,
               sending=0
            WHERE chat_id=? AND week=? AND sending=1 AND message_id IS NULL AND next_attempt_at<=?""",
            (args.message_id, args.message_id, args.chat, args.week, now),
        )
        if not result.rowcount:
            raise ValueError("Нет неподтверждённой отправки старше двух минут")
        return "Результат сверки записан."
    if args.command in ("podium", "announcement"):
        return (
            season_announcement.announcement(conn, season)
            if args.command == "announcement"
            else season_announcement.podium(conn, season)
        )
    if args.command == "cancel":
        if (season and season["frozen_at"]) or (not season and not auto_transition.plan(conn)):
            raise ValueError("Отменить можно только план или паузу до фиксации S1")
        conn.execute("DELETE FROM spy_season_transition WHERE id=2")
        conn.execute("DELETE FROM spy_seasons WHERE id=2 AND frozen_at IS NULL")
        return "Переход отменён. Сезон 1 продолжается."
    if auto_transition.plan(conn) and not (season and season["frozen_at"]):
        raise ValueError(
            "Назначен автоматический переход. Для ручного режима сначала отмените план."
        )
    if args.command == "drain":
        if season and season["frozen_at"]:
            raise ValueError("Итоги S1 уже зафиксированы")
        seasons.prepare(conn, args.start, moscow_now())
        return _status(conn, seasons.schedule(conn))

    if not season or season["start_at"] != moscow_iso(args.start):
        raise ValueError("Дата старта не совпадает с объявленной через drain")
    if season["frozen_at"]:
        return "Итоги S1 уже зафиксированы. Повторных изменений нет."
    if moscow_now() > args.start:
        raise ValueError("Дата старта прошла. Отмените паузу и назначьте новый срок")
    if pending := seasons.blockers(conn):
        raise ValueError(f"Есть незакрытые обязательства {pending}")
    _backup(args.db, args.backup)
    seasons.freeze(conn, moscow_now(), reset_economy=args.reset_economy)
    return f"Итоги S1 зафиксированы. Копия проверена — {args.backup}\n" + _status(
        conn, seasons.schedule(conn)
    )


def main(argv=None):
    args = _arguments(argv)
    readonly = args.command in ("status", "podium", "announcement")
    try:
        with closing(_open(args.db, "ro" if readonly else "rw")) as conn, conn:
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("BEGIN" if readonly else "BEGIN IMMEDIATE")
            result = _run(conn, args)
    except (OSError, sqlite3.Error, ValueError) as exc:
        print(f"Операция не выполнена. {exc}", file=sys.stderr)
        return 1
    print(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
