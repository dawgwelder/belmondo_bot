"""Local operator commands for S1 → S2. Never creates or migrates the game DB."""

import argparse
import os
import sqlite3
import sys
from contextlib import closing
from datetime import date, datetime, time
from pathlib import Path
from tempfile import TemporaryDirectory

from time_utils import MOSCOW, moscow_iso, moscow_now

from . import season_observation, seasons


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
    post = commands.add_parser(
        "recover-post", help="Сверить неподтверждённую отправку с историей чата"
    )
    post.add_argument("--chat", type=int, required=True)
    post.add_argument("--week", type=int, choices=range(1, 8), required=True)
    recovery = post.add_mutually_exclusive_group(required=True)
    recovery.add_argument("--message-id", type=int)
    recovery.add_argument("--absent", action="store_true")
    commands.add_parser("cancel", help="Отменить паузу до фиксации итогов")
    drain = commands.add_parser("drain", help="Остановить новые события и дуэли")
    warning = "Перед фиксацией остановите бота и другие процессы записи в игровую БД."
    freeze = commands.add_parser("freeze", help=warning, description=warning)
    for subcommand in (drain, freeze):
        subcommand.add_argument("--start", required=True, type=_start, metavar="YYYY-MM-DD")
    freeze.add_argument(
        "--backup", required=True, type=Path, help="Новый файл для проверенной резервной копии"
    )
    return parser.parse_args(argv)


def _open(path, mode="ro"):
    uri = path.resolve(strict=True).as_uri()
    conn = sqlite3.connect(f"{uri}?mode={mode}", uri=True, isolation_level=None)
    conn.row_factory = sqlite3.Row
    return conn


def _backup(source, target):
    """A second connection sees all commits before the writer acquired BEGIN IMMEDIATE."""
    for suffix in ("", "-wal", "-shm", "-journal"):
        if os.path.lexists(str(target) + suffix):
            raise ValueError(
                "Файл копии или его служебные файлы уже существуют. Укажите новый путь"
            )
    with TemporaryDirectory(prefix=".season-", dir=target.parent) as temp:
        staged = Path(temp) / "backup.sqlite3"
        with closing(_open(source)) as reader, closing(sqlite3.connect(staged)) as copy:
            reader.backup(copy)
            # Produce a standalone database even when the game is in WAL mode.
            copy.execute("PRAGMA journal_mode=DELETE")
        with closing(_open(staged)) as check:
            if check.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("Нарушена целостность резервной копии")
            if check.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise ValueError("Нарушены внешние ключи резервной копии")
        staged.chmod(0o600)
        # Publish only a complete copy. link() refuses an existing destination
        # even if it appeared during backup or verification.
        os.link(staged, target)


def _podium(conn, season, *, announcement=False):
    if not season or not season["frozen_at"]:
        raise ValueError("Итоги S1 ещё не зафиксированы")
    medals = ("🥇", "🥈", "🥉")
    winners = {
        medals[rank - 1]: name
        for rank, name in conn.execute(
            "SELECT rank, public_name FROM season_standings WHERE season_id=1 AND rank<=3 ORDER BY rank"
        )
    }
    if announcement:
        note = Path(__file__).resolve().parents[1] / "docs" / "spy-game-season-2-chat.txt"
        lines = []
        for line in note.read_text(encoding="utf-8").splitlines():
            if line[:1] in medals:
                if line[:1] not in winners:
                    continue
                line = f"{line[0]} {winners[line[0]]} · {line[2:]}"
            lines.append(line)
        return "\n".join(lines)
    names = "\n".join(f"{medal} {name}" for medal, name in winners.items())
    return "🏆 Spy Clicker · Итоги первого сезона\n" + (names or "Участников не было.")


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
    players = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    archived = conn.execute("SELECT COUNT(*) FROM season_standings WHERE season_id=1").fetchone()[0]
    pending = ", ".join(f"{key}={value}" for key, value in seasons.blockers(conn).items())
    return f"{phase}\nПрофилей {players} · в архиве S1 {archived}\nОткрытые обязательства — {pending or 'нет'}"


def _run(conn, args):
    season = seasons.schedule(conn)
    if args.command == "status":
        pending = "".join(
            f"\nПроверьте отправку · чат {chat} · неделя {week}"
            for chat, week in conn.execute("SELECT chat_id,week FROM season_posts WHERE sending=1")
        )
        return (
            _status(conn, season) + season_observation.report(conn, season, moscow_now()) + pending
        )
    if args.command == "recover-post":
        if not args.absent and args.message_id <= 0:
            raise ValueError("Укажите положительный номер сообщения")
        now = moscow_iso(moscow_now())
        result = conn.execute(
            """UPDATE season_posts SET message_id=?,sending=0
            WHERE chat_id=? AND week=? AND sending=1 AND message_id IS NULL AND next_attempt_at<=?""",
            (args.message_id, args.chat, args.week, now),
        )
        if not result.rowcount:
            raise ValueError("Нет неподтверждённой отправки старше двух минут")
        return "Результат сверки записан."
    if args.command in ("podium", "announcement"):
        return _podium(conn, season, announcement=args.command == "announcement")
    if args.command == "cancel":
        if not season or season["frozen_at"]:
            raise ValueError("Отменить можно только начатую паузу до фиксации S1")
        conn.execute("DELETE FROM spy_seasons WHERE id=2 AND frozen_at IS NULL")
        return "Пауза отменена. Сезон 1 продолжается."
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
    seasons.freeze(conn, moscow_now())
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
