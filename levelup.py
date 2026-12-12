"""Level UP: бот заходит в игру и раз в 10 минут «нажимает ходьбу» на 2 секунды.

Логика не привязана к сети: ей передаётся объект api движка PyRakBR (BotAPI),
поэтому её можно проверить тестом с подставным api и часами.
"""
import math
import random
import time

from story_gps import point

WALK_SECONDS = 2.0        # сколько секунд держим движение вперёд
WALK_INTERVAL = 600.0     # каждые 10 минут
FIRST_DELAY = WALK_INTERVAL
RETRY_DELAY = 30.0        # если в момент прогулки персонаж не готов (диалог, заморозка…)
WALK_DISTANCE = 3.0      # радиус прогулок вокруг точки появления
WALK_SPEED = 0.75         # метров в секунду
SPAWN_RETRY = 30.0        # как часто повторно выбирать спавн, если меню ещё открыто
KEYS_MODE = "always"      # клавиши во время движения: движок сам нажимает «вперёд» (см. docs/MOVEMENT.md)


class LevelUpWalker:
    def __init__(self, interval=WALK_INTERVAL, walk_seconds=WALK_SECONDS, first_delay=FIRST_DELAY,
                 distance=WALK_DISTANCE, rng=None, clock=time.monotonic, wall=time.time, *, walks=0):
        self.interval = interval
        self.walk_seconds = walk_seconds
        self.next_walk = None
        self.walk_delay = first_delay
        self.distance = distance
        self.rng = rng or random.Random()
        self.clock = clock
        self.wall = wall
        self.walks = walks
        self.last_walk = None   # время последней прогулки (unix)
        self.reset()

    def reset(self):
        """Сбросить движение и спавн, сохранив оставшееся игровое время."""
        self.pause()
        self.retry_at = 0.0
        self.walk_until = None
        self.move_id = None
        self.origin = None
        self.spawn = None
        self.spawn_at = None

    def pause(self):
        deadline = self.next_walk
        if deadline is not None:
            self.walk_delay = max(0.0, deadline - self.clock())
            self.next_walk = None

    @property
    def walking(self):
        return self.walk_until is not None

    def seconds_to_next(self):
        deadline = self.next_walk
        if deadline is None:
            return None
        return max(0.0, max(deadline, self.retry_at) - self.clock())

    def snapshot(self):
        left = self.seconds_to_next()
        delay = self.walk_delay if self.next_walk is None else max(0.0, self.next_walk - self.clock())
        return {"walks": self.walks, "last_walk": self.last_walk, "walking": self.walking,
                "next_walk_in": math.ceil(delay if left is None else left), "walk_delay": delay}

    def tick(self, api, in_world, ready, spawn_options=None, allow_walk=True, *, spawn=None):
        """Один шаг. Возвращает список заметок для журнала бота."""
        notes = []
        now = self.clock()

        spawn_changed = spawn != self.spawn
        if not in_world or not allow_walk:
            self.pause()
        if self.walking:
            finished = in_world and allow_walk and not spawn_changed and now >= self.walk_until
            if finished or not in_world or not allow_walk or spawn_changed:
                self.walk_until = None
                movement_id, self.move_id = self.move_id, None
                try:
                    if api.StopMoveToCoord(movement_id=movement_id):
                        status = "завершена" if finished else "прервана"
                        notes.append(f"Прогулка {self.walks} · {status}")
                except Exception as exc:
                    notes.append("Level UP: ошибка остановки движения (" + type(exc).__name__ + ")")
            if not spawn_changed:
                return notes

        if spawn_changed:
            self.reset()
            self.spawn = spawn

        first_spawn = next((v for v in (spawn_options or []) if type(v) is int), None)
        if first_spawn is not None and (self.spawn_at is None or now - self.spawn_at >= SPAWN_RETRY):
            self.spawn_at = now
            try:
                sent = api.select_spawn(first_spawn)
                notes.append(f"Level UP: выбор спавна {first_spawn} " + ("отправлен" if sent else "не отправлен"))
            except Exception as exc:
                notes.append("Level UP: ошибка выбора спавна (" + type(exc).__name__ + ")")
            return notes

        if not allow_walk or not in_world:
            return notes

        if self.next_walk is None:
            self.next_walk = now + self.walk_delay
            notes.append(f"Level UP: прогулка {self.walks + 1} через {math.ceil(self.walk_delay)} сек.")
        if self.origin is None and ready:
            self.origin = point(api.getbotposition())
        if now < max(self.next_walk, self.retry_at):
            return notes
        if not ready or self.origin is None:
            self.retry_at = now + RETRY_DELAY
            notes.append("Level UP: персонаж не готов к движению, повтор через 30 сек.")
            return notes

        try:
            position = point(api.getbotposition())
            if position is None:
                raise ValueError("missing position")
            if math.dist(position, self.origin) > self.distance:
                self.retry_at = now + RETRY_DELAY
                return notes + ["Level UP: персонаж отошёл от спавна, прогулка отложена"]
            x, y, z = position
            origin_x, origin_y, _ = self.origin
            dx, dy = origin_x - x, origin_y - y
            heading = math.atan2(dy, dx) if math.hypot(dx, dy) >= 0.2 else self.rng.uniform(0.0, 2.0 * math.pi)
            # PyRakBR uses distance per nominal sync interval, not meters per second.
            sync = api.session.sync
            step = WALK_SPEED * (sync.rate_player_min + sync.rate_player_max) * 0.5
            movement_id = api.MoveToCoord(
                origin_x + self.distance * math.cos(heading), origin_y + self.distance * math.sin(heading), z,
                mode="walk", coord_delay=step, randomization=0, accel_time=0.0,
                movement_keys_mode=KEYS_MODE, movement_direction_control=(True, True, 0), stop_on_dialog=False,
            )
            if type(movement_id) is not int or movement_id <= 0:
                raise ValueError("invalid movement ID")
        except Exception as exc:
            self.retry_at = now + RETRY_DELAY
            notes.append("Level UP: не удалось начать движение (" + type(exc).__name__ + "), повтор через 30 сек.")
            return notes

        self.move_id = movement_id
        self.walk_until = now + self.walk_seconds
        intervals = int((now - self.next_walk) // self.interval) + 1
        self.next_walk += intervals * self.interval
        self.retry_at = 0.0
        self.walks += 1
        self.last_walk = self.wall()
        notes.append(f"Прогулка {self.walks} · началась")
        return notes
