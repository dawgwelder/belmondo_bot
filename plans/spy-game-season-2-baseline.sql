-- Приложение к плану «Второй канал». SQLite с JSON1 и оконными функциями.
-- sqlite3 -readonly -header -bail <путь-к-копии-БД> < plans/spy-game-season-2-baseline.sql
-- Только агрегаты. Четыре полные недели МСК, по времени создания события.
-- После миграции 021 created_at уже хранится с московским смещением.
PRAGMA query_only = ON;
BEGIN;

SELECT max(version) AS schema_version FROM schema_migrations;

WITH cohort AS (
    SELECT chat_id, message_id IS NOT NULL AND json_extract(payload_json, '$.manual') = 0 AS included
    FROM game_events WHERE created_at >= '2026-11-16' AND created_at < '2026-12-14'
)
SELECT count(*) AS created, sum(included) AS published_automatic,
       count(DISTINCT CASE WHEN included THEN chat_id END) AS chats
FROM cohort;

-- Один запуск на событие в столбце with_run, даже если его открывали несколько игроков.
-- В ряде режимов действие в Telegram вообще не создаёт строку в *_runs.
WITH events AS (
    SELECT id, event_type, status FROM game_events
    WHERE created_at >= '2026-11-16' AND created_at < '2026-12-14'
      AND message_id IS NOT NULL AND json_extract(payload_json, '$.manual') = 0
), runs AS (
    SELECT event_id, status = 'won' AS won, 0 AS committed FROM dead_drop_game_runs
    UNION ALL SELECT event_id, status = 'won', 0 FROM intercept_game_runs
    UNION ALL SELECT event_id, status = 'won', 0 FROM find_mole_game_runs
    UNION ALL SELECT event_id, status = 'won', committed_at IS NOT NULL FROM death_mission_runs
), per_event AS (
    SELECT e.id, e.event_type, e.status, count(r.event_id) AS runs,
           coalesce(max(r.won), 0) AS won, coalesce(max(r.committed), 0) AS committed
    FROM events e LEFT JOIN runs r ON r.event_id = e.id GROUP BY e.id
)
SELECT event_type, count(*) AS published, sum(status = 'resolved') AS resolved,
       sum(status = 'expired') AS expired, sum(runs > 0) AS with_run,
       sum(runs) AS runs, sum(won) AS run_wins, sum(committed) AS death_commits
FROM per_event GROUP BY event_type ORDER BY published DESC;

-- Число событий с конкретным исходом, число игроков и число личных исходов.
-- Позволяет отдельно проверить текстовые ответы, обмены и выдачу нескольких призов.
SELECT e.event_type, h.outcome, count(DISTINCT e.id) AS events,
       count(DISTINCT h.user_id) AS players, count(*) AS history_rows
FROM game_events e JOIN event_history h ON h.event_id = e.id
WHERE e.created_at >= '2026-11-16' AND e.created_at < '2026-12-14'
  AND e.message_id IS NOT NULL AND json_extract(e.payload_json, '$.manual') = 0
  AND h.user_id IS NOT NULL
GROUP BY e.event_type, h.outcome ORDER BY e.event_type, h.outcome;

WITH participation AS (
    SELECT e.id, e.event_type, count(DISTINCT h.user_id) AS people, count(h.user_id) AS actions
    FROM game_events e LEFT JOIN event_history h
      ON h.event_id = e.id AND h.outcome IN ('started', 'contributed', 'won')
    WHERE e.created_at >= '2026-11-16' AND e.created_at < '2026-12-14'
      AND e.message_id IS NOT NULL AND json_extract(e.payload_json, '$.manual') = 0
      AND e.event_type IN ('recruitment', 'cooperative_operation', 'chase')
    GROUP BY e.id
)
SELECT event_type, people, count(*) AS events, sum(actions = 6) AS six_turns
FROM participation GROUP BY event_type, people ORDER BY event_type, people;

-- Одна победа игрока в событии, даже если выдано шесть призов погони.
-- Набор даёт победу сразу, в том числе когда в конце осталось 1/3 или 2/3.
-- Исходы searched (обыск одной кнопкой) и contributed (вход в группу) очков не дают.
WITH events AS (
    SELECT id, event_type,
           1 + CAST((julianday(substr(created_at, 1, 10)) - julianday('2026-11-16')) / 7 AS INTEGER) AS wk
    FROM game_events
    WHERE created_at >= '2026-11-16' AND created_at < '2026-12-14'
      AND message_id IS NOT NULL AND json_extract(payload_json, '$.manual') = 0
), hits AS (
    SELECT DISTINCT e.id, h.user_id, e.wk, e.event_type
    FROM events e JOIN event_history h ON h.event_id = e.id
    WHERE h.user_id IS NOT NULL AND (
        (e.event_type IN ('recruitment', 'find_mole', 'dead_drop') AND h.outcome = 'won')
        OR (e.event_type IN ('cooperative_operation', 'chase') AND h.outcome = 'rewarded')
        OR (e.event_type = 'intercept' AND h.outcome IN ('won', 'correct'))
    )
), weeks AS (
    SELECT user_id, wk, sum(event_type = 'recruitment') AS net,
           sum(event_type = 'cooperative_operation') AS team,
           sum(event_type = 'chase') AS chase,
           sum(event_type IN ('find_mole', 'dead_drop', 'intercept')) AS intel
    FROM hits GROUP BY user_id, wk
), points AS (
    SELECT *, net + 2 * team + 2 * chase + 3 * intel AS uncapped,
           min(net, 4) + 2 * min(team, 4) + 2 * min(chase, 3) + 3 * min(intel, 3) AS capped
    FROM weeks
), players AS (
    SELECT user_id, sum(uncapped) AS raw, sum(capped) AS score, count(*) AS weeks_played
    FROM points GROUP BY user_id
), ordered AS (
    SELECT *, row_number() OVER (ORDER BY raw DESC) AS raw_place,
           row_number() OVER (ORDER BY score DESC) AS score_place
    FROM players
), summary AS (
    SELECT wk, count(*) AS active, sum(net) AS net, sum(team) AS team,
           sum(chase) AS chase, sum(intel) AS intel, sum(capped = 27) AS maxed,
           sum(uncapped) AS uncapped, sum(capped) AS capped
    FROM points GROUP BY wk
)
SELECT CAST(wk AS TEXT) AS period, active, net, team, chase, intel, maxed, uncapped, capped,
       NULL AS played_all_weeks, NULL AS top3_raw_pct, NULL AS top3_capped_pct
FROM summary
UNION ALL
SELECT 'all', (SELECT count(*) FROM players), sum(net), sum(team), sum(chase), sum(intel),
       sum(maxed), sum(uncapped), sum(capped),
       (SELECT sum(weeks_played = 4) FROM ordered),
       (SELECT round(100.0 * sum(CASE WHEN raw_place <= 3 THEN raw ELSE 0 END) / sum(raw), 1) FROM ordered),
       (SELECT round(100.0 * sum(CASE WHEN score_place <= 3 THEN score ELSE 0 END) / sum(score), 1) FROM ordered)
FROM summary;

-- Отдельный срез для анонса, с первой публикации по 19 декабря включительно.
WITH events AS (
    SELECT id, created_at, event_type FROM game_events
    WHERE created_at < '2026-12-20' AND message_id IS NOT NULL
      AND json_extract(payload_json, '$.manual') = 0
)
SELECT min(substr(e.created_at,1,10)) AS first_day,
       count(DISTINCT e.id) AS published,
       count(DISTINCT CASE WHEN e.event_type='chase' AND h.outcome='rewarded' THEN e.id END) AS chases,
       count(DISTINCT CASE WHEN e.event_type='dead_drop' AND h.outcome='won' THEN e.id END) AS safes,
       count(DISTINCT CASE WHEN e.event_type='find_mole' AND h.outcome='won' THEN e.id END) AS moles,
       count(DISTINCT CASE WHEN e.event_type='cooperative_operation' AND h.outcome='rewarded' THEN e.id END) AS teams
FROM events e LEFT JOIN event_history h ON h.event_id=e.id AND h.user_id IS NOT NULL;

-- Финальные правила S2 на действиях S1. Недели 1–4, без дел недели.
-- Доходы и расходы реальны для старых сетей. Новая экономика здесь не моделируется.
WITH sources AS (
    SELECT DISTINCT e.id, e.created_at, h.user_id, e.event_type AS kind
    FROM game_events e JOIN event_history h ON h.event_id=e.id
    WHERE e.message_id IS NOT NULL AND e.status<>'cancelled'
      AND h.user_id IS NOT NULL AND h.event_type=e.event_type AND h.chat_id=e.chat_id
      AND json_extract(e.payload_json,'$.manual')=0 AND (
          (e.event_type IN ('recruitment','find_mole','dead_drop') AND h.outcome='won')
          OR (e.event_type IN ('cooperative_operation','chase') AND h.outcome='rewarded')
          OR (e.event_type='intercept' AND h.outcome IN ('won','correct'))
          OR (e.event_type IN ('handler','npc') AND h.outcome='exchanged')
      )
    UNION ALL
    SELECT id, created_at, user_id, action FROM economy_history
    WHERE source_event_id IS NULL AND (
        (action='exchange' AND json_extract(metadata_json,'$.source')='operational_center')
        OR (action='prestige' AND recipe_id='reputation')
    )
    UNION ALL
    SELECT id, created_at, user_id, 'agency' FROM agency_history
), weekly AS (
    SELECT user_id,
           1 + CAST((julianday(substr(created_at,1,10))-julianday('2026-11-16'))/7 AS INTEGER) AS wk,
           sum(kind IN ('handler','npc','exchange')) AS trades,
           sum(kind IN ('prestige','agency')) AS promotions,
           sum(kind='recruitment') AS net, sum(kind='cooperative_operation') AS team,
           sum(kind='chase') AS chase, sum(kind IN ('find_mole','dead_drop','intercept')) AS intel
    FROM sources WHERE created_at>='2026-11-16' AND created_at<'2026-12-14'
    GROUP BY user_id, wk
), points AS (
    SELECT user_id, wk,
           3*min(3,trades) + 5*(trades>=4 OR promotions>0) AS development,
           min(net,4) + 2*min(team,2) + 2*min(chase,2) AS events,
           min(intel,5) AS investigations,
           4*(trades>0 AND CASE wk
               WHEN 1 THEN net AND intel WHEN 2 THEN team AND intel
               WHEN 3 THEN net AND chase WHEN 4 THEN chase AND intel END) AS contract
    FROM weekly
), scores AS (
    SELECT *, development+events+investigations+contract AS total FROM points
), players AS (
    SELECT sum(total) AS score, row_number() OVER (ORDER BY sum(total) DESC) AS place
    FROM scores GROUP BY user_id
)
SELECT count(DISTINCT user_id) AS players, count(*) AS player_weeks,
       sum(development=14) AS max_development, sum(contract=4) AS contracts,
       sum(total=35) AS max_without_case, sum(total) AS awarded,
       round(100.0*(SELECT sum(score) FROM players WHERE place<=3)/sum(total),1) AS top3_pct
FROM scores;

ROLLBACK;
