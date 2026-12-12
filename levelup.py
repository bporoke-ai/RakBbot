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
                 distance=WALK_DISTANCE, rng=None, clock=time.monotonic, wall=time.time):
        self.interval = interval
        self.walk_seconds = walk_seconds
        self.first_delay = first_delay
        self.distance = distance
        self.rng = rng or random.Random()
        self.clock = clock
        self.wall = wall
        self.walks = 0
        self.last_walk = None   # время последней прогулки (unix)
        self.reset()

    def reset(self):
        """Вызывать при (пере)подключении: таймеры привязаны к сессии."""
        self.next_walk = None
        self.walk_until = None
        self.move_id = None
        self.origin = None
        self.spawn = None
        self.spawn_at = None

    @property
    def walking(self):
        return self.walk_until is not None

    def seconds_to_next(self):
        if self.next_walk is None:
            return None
        return max(0.0, self.next_walk - self.clock())

    def snapshot(self):
        left = self.seconds_to_next()
        return {"walks": self.walks, "last_walk": self.last_walk, "walking": self.walking,
                "next_walk_in": None if left is None else round(left)}

    def tick(self, api, in_world, ready, spawn_options=None, allow_walk=True, *, spawn=None):
        """Один шаг. Возвращает список заметок для журнала бота."""
        notes = []
        now = self.clock()

        spawn_changed = spawn != self.spawn
        if self.walking:
            if spawn_changed or not in_world or not allow_walk or now >= self.walk_until:
                self.walk_until = None
                movement_id, self.move_id = self.move_id, None
                try:
                    if api.StopMoveToCoord(movement_id=movement_id):
                        notes.append("Level UP: прогулка 2 сек. завершена")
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
            self.next_walk = None
            return notes

        if self.next_walk is None:
            if not ready:
                return notes
            self.origin = point(api.getbotposition())
            if self.origin is None:
                return notes
            self.next_walk = now + self.first_delay
            notes.append(f"Level UP: в игре, первая прогулка через {int(self.first_delay)} сек.")
            return notes
        if now < self.next_walk:
            return notes
        if not ready:
            self.next_walk = now + RETRY_DELAY
            notes.append("Level UP: персонаж не готов к движению, повтор через 30 сек.")
            return notes

        try:
            position = point(api.getbotposition())
            if position is None:
                raise ValueError("missing position")
            if math.dist(position, self.origin) > self.distance:
                self.next_walk = now + RETRY_DELAY
                return ["Level UP: персонаж отошёл от спавна, прогулка отложена"]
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
            self.next_walk = now + RETRY_DELAY
            notes.append("Level UP: не удалось начать движение (" + type(exc).__name__ + "), повтор через 30 сек.")
            return notes

        self.move_id = movement_id
        self.walk_until = now + self.walk_seconds
        self.next_walk = now + self.interval
        self.walks += 1
        self.last_walk = self.wall()
        notes.append(f"Level UP: прогулка №{self.walks} начата")
        return notes
