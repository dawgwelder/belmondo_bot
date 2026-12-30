"""Public S1 results for the S2 launch, shared by Telegram and the operator CLI."""
from pathlib import Path

NOTE = Path(__file__).resolve().parents[1] / "docs" / "spy-game-season-2-chat.txt"
MEDALS = ("🥇", "🥈", "🥉")


def _winners(conn, season):
    if not season or not season["frozen_at"]:
        raise ValueError("Итоги S1 ещё не зафиксированы")
    return {
        MEDALS[rank - 1]: name
        for rank, name in conn.execute(
            "SELECT rank, public_name FROM season_standings WHERE season_id=1 AND rank<=3 ORDER BY rank"
        )
    }


def podium(conn, season):
    names = "\n".join(f"{medal} {name}" for medal, name in _winners(conn, season).items())
    return "🏆 Spy Clicker · Итоги первого сезона\n" + (names or "Участников не было.")


def announcement(conn, season):
    winners = _winners(conn, season)
    lines = []
    for line in NOTE.read_text(encoding="utf-8").splitlines():
        if line.startswith("🔄 ") and not season["economy_reset_at"]:
            line = "🔄 Ваша сеть, служба и инвентарь сохранены. Сезонные очки начинаются с нуля."
        if line[:1] in MEDALS:
            if line[:1] not in winners:
                continue
            line = f"{line[0]} {winners[line[0]]} · {line[2:]}"
        lines.append(line)
    text = "\n".join(lines)
    if not text or len(text.encode("utf-16-le")) // 2 > 4096:
        raise ValueError("Патчноут должен помещаться в одно сообщение")
    return text
