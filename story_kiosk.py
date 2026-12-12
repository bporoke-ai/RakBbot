"""Quest-local food menu and footpath. IDs always come from the current UI or configuration."""
import math
import re
import time

from story_gps import point
from tutorial import KIOSK_TASK, kiosk_marker, normalize, slava_positions

# Player positions in 1000163617.mp4, 00:10–00:15. Only this spawn has a recorded kiosk.
START = (2748.46, -2442.06, 21.81)
PATH = ((2748.44, -2439.89, 21.81), (2747.09, -2431.48, 21.81),
        (2744.60, -2429.13, 21.82), (2744.26, -2428.93, 21.82))
FOODS = ("сосиска в тесте", "хот-дог", "чебурек", "пирожок")
TITLES = {"меню ларька", "уличный киоск", "киоск", "ларек", "ларёк"}
RUBLES = r"(?:₽|р\.?|руб(?:\.|лей|ля)?)"
PRICE = re.compile(r"(\d{1,8})\s*" + RUBLES + r"?")
ROW = re.compile(r"(?:\d+[.)]\s*)?(" + "|".join(FOODS) + r")\s+(?:[-–—]\s*)?(\d{1,8})\s*" + RUBLES + r"?")


def food_choice(rows, cap):
    """Prefer the recorded dish, otherwise the cheapest available solid food."""
    if type(cap) is not int or cap <= 0 or not isinstance(rows, list):
        return None
    options, seen, duplicates = [], set(), set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        item_id = row.get("id", row.get("item_id"))
        if type(item_id) is not int or item_id <= 0:
            continue
        if item_id in seen:
            duplicates.add(item_id)
        seen.add(item_id)
        name = normalize(row.get("name", row.get("title", row.get("n")))).replace("хот дог", "хот-дог")
        price = row.get("price", row.get("cost"))
        if isinstance(price, str):
            match = PRICE.fullmatch(normalize(price))
            price = int(match[1]) if match else None
        if (row.get("currency") != "RUB_GAME" or name not in FOODS
                or type(price) is not int or not 0 < price <= cap
                or row.get("disabled") or row.get("premium") or row.get("donate")
                or not row.get("available", True) or not row.get("enabled", True)
                or row.get("item_id", item_id) != item_id):
            continue
        options.append((name != FOODS[0], price, item_id, name))
    best = min((o for o in options if o[2] not in duplicates), default=None)
    return best[1:] if best else None


def food_dialog_row(title, body, style, first, cap):
    if title not in TITLES or style not in (2, 4, 5) or first != "купить":
        return None
    lines = body.splitlines()[int(style == 5):]
    rows = []
    for i, line in enumerate(lines):
        match = ROW.fullmatch(normalize(line).replace("хот дог", "хот-дог"))
        if match:
            rows.append(dict(name=match[1], price=int(match[2]), id=i + 1, currency="RUB_GAME"))
    choice = food_choice(rows, cap)
    return choice[1] - 1 if choice else None


def menu_rows(data):
    """Only SHOP_FOOD may supply the in-game currency context without a row currency."""
    cur = data.get("currency", "RUB_GAME")
    if cur != "RUB_GAME" or data.get("premium") or data.get("donate"):
        return []
    for section in (data, data.get("data"), data.get("menu")):
        if isinstance(section, list):
            section = {"items": section}
        if not isinstance(section, dict):
            continue
        for key in ("items", "products", "foods", "list", "it"):
            if key not in section:
                continue
            rows = section[key]
            if (not isinstance(rows, list) or cur != "RUB_GAME"
                    or section.get("currency", cur) != "RUB_GAME" or section.get("premium") or section.get("donate")):
                return []
            return [dict(row, currency=row.get("currency", cur)) for row in rows if isinstance(row, dict)]
    return None


def near(pos, target):
    return target and math.dist(pos, target) <= 40 and abs(pos[2] - target[2]) <= 4


def kiosk_target(pos, icons, labels, pickups, checkpoint, previous=None):
    """A lone quest icon is usable on foot, but never invent a pickup ID."""
    npcs = list(slava_positions(labels))
    if point(previous):
        npcs.append(previous)
    if math.dist(pos, START) < 30:
        npcs.append(START)
    def usable(p):
        return near(pos, p) and all(math.dist(p[:2], npc[:2]) > 3 for npc in npcs)
    markers = {key: m for key, m in icons.items() if isinstance(m, dict)
               and m.get("type") == 85 and m.get("style") == 0 and usable(point(m.get("position")))}
    pair = kiosk_marker(KIOSK_TASK, markers, pickups, pos)
    if pair:
        return pair[2], pair[0], "метка и точка взаимодействия"
    named = [point(l.get("position")) for l in labels if isinstance(l, dict)
             and normalize(l.get("text")).replace("ё", "е") in TITLES]
    named = [p for p in named if usable(p)]
    if len(named) == 1:
        return (named[0][0], named[0][1], pos[2]), None, "вывеска"
    pin = point(checkpoint[:3]) if isinstance(checkpoint, (tuple, list)) else None
    unique = {tuple(m["position"]) for m in markers.values()}
    if len(unique) == 1:
        target = unique.pop()
        if usable(pin) and math.dist(target, pin) < 2:
            return pin, None, "метка задания"
        return target, None, "метка карты"
    if usable(pin) and (not unique or sum(math.dist(pin, p) < 2 for p in unique) == 1):
        return pin, None, "метка задания"
    return None, None, None


class KioskRun:
    """One per quest, never shared between bots. Only the worker loop calls the game API."""
    def __init__(self, previous=None):
        self.previous = point(previous)
        self.open = self.closed = self.plain = False
        self.opened_at = self.next_try = 0.0
        self.rows = None
        self.attempts = self.path_index = self.retries = 0
        self.move_id = self.destination = None
        self.recorded = bool(self.previous and math.dist(START, self.previous) <= 3)
        self.buy_at = None
        self.unsafe = False
        self.generation = 0
        self.status = "Ищу киоск рядом со спавном"
        self.last_progress = self.remaining = 0.0

    def describe(self):
        if self.closed:
            menu = "меню закрыто"
        elif not self.open:
            menu = "меню еды пока не получено"
        elif self.rows is None:
            menu = "меню открыто без списка блюд"
        elif not self.rows:
            menu = "нет распознанных строк меню"
        else:
            menu = f"строк в меню {len(self.rows)}"
        return f"Попыток открыть киоск {self.attempts}/3 · {menu}"

    def receive(self, data):
        self.generation += 1
        if data.get("c") == 1 and data.get("o") != 1:
            self.open, self.closed, self.plain, self.rows = False, True, False, None
            self.unsafe = False
            return
        # Respect a currency sent before the list, even if a later page omits it.
        if data.get("currency", "RUB_GAME") != "RUB_GAME" or data.get("premium") or data.get("donate"):
            self.unsafe = True
        rows = [] if self.unsafe else menu_rows(data)
        if data.get("o") == 1:
            if not self.open:
                self.opened_at = time.monotonic()
            if self.open and set(data) == {"o"}:
                return
            self.open, self.closed = True, False
            self.rows = rows
            self.plain = set(data) == {"o"}
        elif not self.closed and (self.open or rows is not None):
            if not self.open:
                self.opened_at = time.monotonic()
            self.open, self.plain = True, False
            if rows is not None or any(k in data for k in ("currency", "premium", "donate")):
                self.rows = rows or []

    def stop(self, api):
        if self.move_id is not None:
            api.StopMoveToCoord(movement_id=self.move_id)
            self.move_id = None

    def _walk(self, api, pos, target, source, now):
        left = math.dist(pos, target)
        active = api.getbottargetposition()
        if active is not None:
            if self.move_id is None or point(active) != self.destination:
                self.move_id = None
                return "Киоск · жду завершения другого движения"
            if left < self.remaining - 0.1:
                self.remaining, self.last_progress = left, now
            elif now - self.last_progress > 3:
                self.stop(api)
                self.retries += 1
            return self.status
        if self.move_id is not None:
            self.move_id = None
            self.retries += 1
        if self.retries > 2:
            return "Киоск · путь прерван, проверьте препятствие"
        movement = api.MoveToCoord(*target, mode="walk", stop_on_dialog=True, randomization=0,
                                   completion_distance=0.1, coord_delay=0.82,
                                   movement_keys_mode="always", movement_direction_control=(True, True, 0))
        if type(movement) is not int or movement <= 0:
            self.retries += 1
            return "Киоск · движение отклонено движком"
        self.move_id, self.destination = movement, target
        self.remaining, self.last_progress = left, now
        return f"Бегу к киоску · {source}, {left:.1f} м"

    def approach(self, api, icons, labels, checkpoint, ready, now):
        pos = point(api.getbotposition())
        if not ready or not pos or api.getbotinterior() != 0 or api.getbotsyncstate() != "onfoot":
            self.stop(api)
            return "Киоск · жду управления персонажем на улице"
        target, pickup, source = kiosk_target(pos, icons, labels, api.getallpickups(), checkpoint, self.previous)
        if math.dist(pos, START) <= 3:
            self.recorded = True
        elif math.dist(pos, PATH[-1]) <= 0.35:
            self.recorded, self.path_index = True, len(PATH)
        if self.recorded and (target is None or math.dist(target, PATH[-1]) <= 2):
            while self.path_index < len(PATH) and math.dist(pos, PATH[self.path_index]) <= 0.35:
                self.path_index += 1
                self.retries = 0
            if self.path_index < len(PATH):
                target = PATH[self.path_index]
                source = f"точка {self.path_index+1}/{len(PATH)}"
            elif pickup is None:
                target = PATH[-1]
                source = "точка у прилавка"
        if not near(pos, target):
            self.stop(api)
            return "Киоск · нет однозначной метки в пределах 40 м"
        if self.destination != target and self.move_id is not None:
            self.stop(api)
        if math.dist(pos, target) > 0.35:
            return self._walk(api, pos, target, source, now)
        self.stop(api)
        if api.getbottargetposition() is not None:
            return "Киоск · жду остановки у прилавка"
        if now < self.next_try:
            return self.status
        if self.attempts >= 3:
            return "Киоск · меню не пришло за 3 попытки, проверьте «Интерфейсы»"
        if self.open or self.closed:
            return self.status
        self.attempts += 1
        self.next_try = now + 3.0
        if pickup is not None and self.attempts == 1:
            api.SendPickup(pickup)
            return f"Киоск · активировал точку {pickup}, жду меню"
        api.pickup_interact(18)
        return f"Киоск · нажал взаимодействие {self.attempts}/3, жду меню"
