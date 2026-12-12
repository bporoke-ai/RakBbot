"""LevelUP actions. Fail closed on ambiguous UI, route or inventory data.
No teleport, no paid case opening, no automatic resumption.
"""
import json
import math
import re
from pathlib import Path
from story_guard import skip_label, task_key
from story_gps import LiveGPSDriver
from story_mine import MineController

BUY_TASKS = {"medkit_buy": ("аптечка",),
             "repair_buy": ("ремонтный набор",)}
DRIVE_TASKS = {"drive_shop", "drive_style", "drive_fuel", "leave_fuel",
               "drive_arzamas", "drive_mine", "return_final"}
SHOP_TITLE = "магазин 24/7"
ITEM_TASKS = {"medkit_use": ("medkit", "аптечка"),
              "canister_use": ("canister_item", "канистра с бензином"),
              "repair_use": ("repair_item", "ремонтный набор")}

def named_inventory_item(items, name, cfg):
    """Use only a unique server-provided name and explicit id/slot fields,
    or an independently verified item mapping. No icon/slot guessing."""
    if not isinstance(items, list):
        return None
    if isinstance(cfg, dict) and type(cfg.get("id")) is int:
        id_key, slot_key = cfg.get("id_key"), cfg.get("slot_key")
        if not isinstance(id_key, str) or not isinstance(slot_key, str):
            return None
        candidates = [(i.get(id_key), i.get(slot_key)) for i in items
                      if isinstance(i, dict) and i.get(id_key) == cfg["id"]
                      and type(i.get(id_key)) is int]
    else:
        # The engine returns raw item records. These semantic fields are
        # accepted only if actually present; not assumed to be the live schema.
        candidates = []
        for i in items:
            if not isinstance(i, dict):
                continue
            names = [clean(i[k]) for k in ("name", "title", "item_name") if isinstance(i.get(k), str)]
            if not names or any(n != name for n in names):
                continue
            ids = [i[k] for k in ("ga", "item_id", "id") if k in i]
            slots = [i[k] for k in ("s", "position", "slot") if k in i]
            if (ids and slots and all(type(x) is int and x == ids[0] for x in ids)
                    and all(type(x) is int and x == slots[0] for x in slots)):
                candidates.append((ids[0], slots[0]))
    if len(candidates) != 1:
        return None
    item_id, slot = candidates[0]
    return (item_id, slot) if type(item_id) is int and item_id > 0 and type(slot) is int and slot >= 0 else None


def fuel_quote(menu, max_cost):
    """Normalized quote from a verified fuel-menu adapter, never video constants."""
    if not isinstance(menu, dict) or menu.get("currency") != "RUB_GAME":
        return None
    grade = menu.get("recommended")
    liters = menu.get("liters")
    unit_price = menu.get("unit_price")
    total = menu.get("total")
    if (grade not in ("АИ-92", "АИ-95", "АИ-98", "АИ-100", "ДТ")
        or any(type(x) is not int or x <= 0 for x in (liters, unit_price, total, max_cost))
        or liters > 200 or total != liters * unit_price or total > max_cost):
        return None
    return grade, liters, total


def clean(value):
    return task_key(value).strip(" .:!")

def active_dialog(dialog):
    return isinstance(dialog, dict) and dialog.get("dialog_id") not in (None, -1, 65535)

def dialog_choice(stage, dialog):
    if not active_dialog(dialog):
        return None
    title = clean(dialog.get("dialog_title"))
    body = str(dialog.get("dialog_info") or "")
    first = clean(dialog.get("dialog_button1"))
    second = clean(dialog.get("dialog_button2"))
    if any(skip_label(x) for x in (title, body, first, second)):
        return None
    style = dialog.get("dialog_style")
    if stage in BUY_TASKS and title == SHOP_TITLE and first == "купить" and style in (2,4,5):
        rows = body.replace("\r\n","\n").split("\n")
        if style == 5:
            rows = rows[1:]
        matches = []
        for i, row in enumerate(rows):
            name = clean(row.split("\t")[0])
            name = re.sub(r"^\d+[.)]\s*", "", name)
            # Some servers put the price into the same column.
            name = re.sub(r"\s+\d[\d ]*\s*(?:руб(?:лей)?|₽)\.?$", "", name).strip()
            if name in BUY_TASKS[stage]:
                matches.append(i)
        if len(matches) == 1:
            return {"r":1,"l":matches[0]}
    if style == 0 and stage == "canister" and title == "покупка канистры":
        if first == "да" and second == "нет" and "канистра" in clean(body) and "купить" in clean(body):
            return {"r":1,"i":""}
    if style == 0 and stage == "uniform" and title == "работа шахтера":
        if first == "да" and second == "нет" and "устроиться" in clean(body) and "шахтер" in clean(body):
            return {"r":1,"i":""}
    if style == 0 and stage in ("deliver_ore","quit_mine") and title == "рабочий день - завершен":
        if first == "хорошо" and "рабочий день" in clean(body):
            return {"r":1,"i":""}
    if stage == "gift" and style == 0 and title == "награда" and first == "отлично":
        if "награду за прохождение обучения" in clean(body):
            return {"r":1,"i":""}
    return None

def foreman_answer(stage, npc):
    if stage not in ("enter_mine", "uniform", "quit_mine") or not npc:
        return None
    name, body, buttons = npc
    if clean(name) != "прораб - кириллыч" or not isinstance(buttons, (list, tuple)):
        return None
    text = clean(body)
    if any(skip_label(x) for x in (name, body)) or any(
        not isinstance(b, dict) or skip_label(b.get("text")) for b in buttons):
        return None
    labels = [clean(b.get("text")) for b in buttons]
    wanted = None
    if stage in ("enter_mine", "uniform"):
        if labels == ["да"] and "устрою экскурсию" in text:
            wanted = "да"
        elif labels == ["за работу"] and "за работу" in text:
            wanted = "за работу"
        elif labels == ["далее"] and text:
            wanted = "далее"
    elif stage == "quit_mine" and len(labels) == 2 and set(labels) == {"уволиться", "остаться"}:
        if "хочешь уволиться" in text:
            wanted = "уволиться"
    if wanted is not None:
        b = buttons[labels.index(wanted)]
        if type(b.get("key")) is int and b["key"] >= 0:
            return b["key"]
    return None


def valid_point(p):
    return (isinstance(p, (list, tuple)) and len(p)==3 and
            all(type(x) in (int,float) and math.isfinite(x) for x in p))

class RouteRunner:
    """Ordered waypoint executor, requires a separately verified route.
    Never seeks the nearest waypoint or jumps directly to the destination.
    """
    def __init__(self, points):
        self.points = tuple(tuple(p) for p in points) if isinstance(points,list) and all(valid_point(p) for p in points) else ()
        self.index = 0
        self.pending = False
        self.failed = None
        if len(self.points)<2 or any(math.dist(a,b)>25 or abs(a[2]-b[2])>4
                                      for a,b in zip(self.points,self.points[1:])):
            self.failed = "Маршрут отсутствует или содержит непроверенный разрыв"
    @property
    def finished(self):
        return not self.failed and self.index==len(self.points)
    def tick(self, api, position, active, ready):
        if self.failed or self.finished or not ready or not valid_point(position):
            return None
        if active:
            return None
        point = self.points[self.index]
        dist = math.dist(position, point)
        if dist <= 1.5:
            self.index += 1
            self.pending = False
            return "Достигнута точка маршрута %s/%s" % (self.index,len(self.points))
        if self.pending or self.index == 0 or dist>27 or abs(position[2]-point[2])>5:
            self.failed = "Маршрут прерван или начат не с первой точки"
            return self.failed
        self.pending = True
        api.MoveToCoord(*point, mode="vehicle", stop_on_dialog=True, completion_distance=1.0,
                        randomization=0)
        return "Движение к точке %s/%s" % (self.index+1,len(self.points))

class StoryActions:
    def __init__(self, config=None):
        self.config = config or {}
        self.stage = None
        self.sent = set()
        self.sent_by_stage = {}
        self.status = "Ожидание этапа"
        self.route = None
        self.gps = LiveGPSDriver()
        self.mine = MineController()
        self.fuel_requested = False
        self.case_requested = False
        self.case_collected = False
        self.case_menu = []
        self.prizes = []
        self.inventory_items = []
        self.disconnected = False

    @classmethod
    def load(cls):
        try:
            config = json.loads(Path(__file__).with_name("story_action_config.json").read_text(encoding="utf-8"))
            return cls(config if isinstance(config,dict) else {})
        except (OSError,ValueError):
            return cls()

    def enter(self, stage):
        if self.stage != stage:
            self.stage = stage
            self.sent = self.sent_by_stage.setdefault(stage, set())
            self.route = None
            self.status = "Ожидание интерфейса: "+str(stage)
            if stage != "gift":
                self.case_menu = []
                self.prizes = []
            if stage != "medkit_use":
                self.inventory_items = []

    def disconnect(self):
        self.disconnected = True

    def _once(self, key, action, label):
        if key in self.sent:
            return None
        self.sent.add(key) # no repeated purchase even if outcome is uncertain
        try:
            result = action()
        except Exception as exc:
            self.status = label+": ошибка "+type(exc).__name__+"; повтор отключён"
            return self.status
        self.status = label+(": запрос отклонён; повтор отключён" if result is False
                           else ": запрос отправлен, ждём подтверждения сервера")
        return self.status

    def tick_dialog(self, api, stage, dialog):
        if self.disconnected:
            return None
        self.enter(stage)
        choice = dialog_choice(stage, dialog)
        if choice is None:
            return None
        # Re-read the active dialog before sending. Never answer a stale dialog.
        if api.GetDialog()!=dialog:
            return None
        return self._once("dialog", lambda: api.SendDialogResponse(**choice), "Диалог "+stage)

    def tick_inventory(self, api, stage, items, inventory_open):
        if self.disconnected or stage not in ITEM_TASKS:
            return None
        self.enter(stage)
        if not inventory_open:
            return self._once("inventory_open", api.open_inventory, "Открытие инвентаря")
        config_key, name = ITEM_TASKS[stage]
        match = named_inventory_item(items, name, self.config.get(config_key))
        if match is None:
            self.status = "Нет однозначной записи предмета: " + name
            return None
        item_id, slot = match
        return self._once("use_"+config_key, lambda: api.inventory_action(item_id,19,position=slot),
                          "Использование: "+name)

    def tick_food(self, api, stage, menu):
        """Only an open kiosk menu with unambiguous named, priced options."""
        if self.disconnected or stage != "kiosk" or not isinstance(menu, list):
            return None
        self.enter(stage)
        cap = self.config.get("food_max_cost", 100)
        if type(cap) is not int or cap <= 0:
            return None
        options = [i for i in menu if isinstance(i, dict)
                   and clean(i.get("name")) in ("хот-дог","чебурек","пирожок","сосиска в тесте","кофе","чай")
                   and type(i.get("id")) is int and i["id"] > 0
                   and type(i.get("price")) is int and 0 < i["price"] <= cap
                   and i.get("currency") == "RUB_GAME"]
        if not options:
            self.status = "Меню киоска: нет подтверждённых цен и ID"
            return None
        # Buy the least expensive food (not drinks) if available.
        foods = [i for i in options if clean(i["name"]) not in ("кофе","чай")]
        if not foods:
            return None
        item = min(foods, key=lambda x:(x["price"],x["id"]))
        return self._once("food_buy",lambda:api.setbotfood(item["id"]),"Покупка еды: "+item["name"])

    def tick_styling(self, api, stage, menu, ready):
        """Apply the free black preset shown in the tutorial.
        Menu and methods are a test-server adapter contract, not wire IDs.
        """
        if self.disconnected or stage != "drive_style" or not ready:
            return None
        self.enter(stage)
        if not isinstance(menu, dict) or menu.get("open") is not True:
            return None
        if menu.get("currency") != "RUB_GAME" or clean(menu.get("title")) not in ("стайлинг центр", "стайлинг-центр"):
            self.status = "Стайлинг: неподтверждённое меню"
            return None
        colors = menu.get("colors")
        if not isinstance(colors, list):
            return None
        matches = [c for c in colors if isinstance(c, dict)
                   and c.get("rgb") == [0, 0, 0]
                   and type(c.get("id")) is int and c["id"] >= 0
                   and type(c.get("price")) is int and c["price"] == 0]
        if len(matches) != 1:
            self.status = "Стайлинг: нет однозначного бесплатного чёрного цвета"
            return None
        color_id = matches[0]["id"]
        select = getattr(api, "select_story_color", None)
        buy = getattr(api, "buy_story_color", None)
        if not callable(select) or not callable(buy):
            self.status = "Стайлинг: отсутствует проверенный адаптер"
            return None
        if "style_buy" in self.sent:
            return None
        if type(menu.get("selected_id")) is not int or menu["selected_id"] != color_id:
            return self._once("style_select", lambda: select(color_id), "Выбор чёрного цвета")
        if type(menu.get("total")) is not int or menu["total"] != 0:
            self.status = "Стайлинг: стоимость не равна 0"
            return None
        return self._once("style_buy", lambda: buy(color_id, 0), "Покупка чёрного цвета")

    def tick_fuel(self, api, stage, menu, ready):
        """Refueling requires a verified live adapter; no raw guessed packets."""
        if self.disconnected or stage != "refuel" or not ready:
            return None
        self.enter(stage)
        if self.fuel_requested:
            return None
        quote = fuel_quote(menu, self.config.get("fuel_max_cost", 5000))
        pay = getattr(api, "pay_story_fuel", None)
        if quote is None or not callable(pay) or menu.get("open", True) is not True:
            self.status = "АЗС: ожидается проверенное меню и адаптер оплаты"
            return None
        grade, liters, total = quote
        # A newer adapter exposes the actual current selection separately.
        # Wait for the refreshed quote before paying, rather than assuming a click succeeded.
        if "selected" in menu and menu["selected"] != grade:
            select = getattr(api, "select_story_fuel", None)
            if not callable(select):
                self.status = "АЗС: нет адаптера выбора рекомендованного топлива"
                return None
            return self._once("fuel_select", lambda: select(grade),
                              "Выбор рекомендованного топлива " + grade)
        if menu.get("open", True) is not True:
            return None
        self.fuel_requested = True
        return self._once("fuel_pay", lambda: pay(grade,liters,total),
                          "Заправка "+grade+", "+str(liters)+" л")

    def tick_case(self, api, stage, available_cases, prize_ids):
        if self.disconnected or stage!="gift":
            return None
        self.enter(stage)
        # ID must match the specific tutorial gift and be present in owned cases.
        case_id=self.config.get("tutorial_case_id")
        if type(case_id) is not int or case_id<=0:
            self.status="ID учебного кейса не подтверждён"
            return None
        if self.case_requested:
            if (not self.case_collected and isinstance(prize_ids,list) and prize_ids
                and all(type(p) is int and p>0 for p in prize_ids)):
                self.case_collected=True
                return self._once("case_collect",lambda:api.CaseCollectReward(prize_ids),
                                  "Получение награды кейса")
            return None
        matches=[c for c in available_cases if isinstance(c,dict)
                 and c.get("case_id")==case_id and type(c.get("count")) is int and c["count"]>0]
        if len(matches)!=1:
            self.status="Учебный кейс отсутствует среди принадлежащих игроку кейсов"
            return None
        if prize_ids:
            self.status="Уже открыт экран награды; автоматическое открытие запрещено"
            return None
        self.case_requested=True
        return self._once("case_open",lambda:api.CaseOpen(case_id,skip_animation=False),
                          "Открытие принадлежащего игроку кейса")

    def tick_route(self, api, stage, position, ready, live_gps=None):
        if self.disconnected or stage not in DRIVE_TASKS:
            return None
        self.enter(stage)
        if live_gps is not None:
            note = self.gps.tick(api,stage,position,ready,live_gps)
            self.status = self.gps.status
            return note
        if self.route is None:
            routes=self.config.get("routes",{})
            route=routes.get(stage) if isinstance(routes,dict) else None
            if not isinstance(route,dict) or route.get("verified") is not True:
                self.status="Нет проверенного дорожного маршрута: "+stage
                return None
            self.route=RouteRunner(route.get("points"))
        note=self.route.tick(api,position,api.getbottargetposition() is not None,ready)
        if note or self.route.failed:
            self.status=note or self.route.failed
        return note

    def tick_mine(self, api, stage, labels, position, ready, checkpoint=None):
        """Continue the mining portion only after the actual hiring dialog.
        A server task transition, never a timer, authorizes delivery.
        """
        if self.disconnected or stage != "uniform" or "dialog" not in self.sent_by_stage.get("uniform", set()):
            return None
        get_state = getattr(api, "get_story_mine_state", None)
        state = get_state() if callable(get_state) else None
        if isinstance(state, dict) and state.get("phase") in ("digging", "timing", "success", "failed"):
            if api.getbottargetposition() is not None:
                api.StopMoveToCoord()
                return None
            note = self.mine.tick(api, stage, state)
            self.status = self.mine.status
            return note
        if not ready or api.getbottargetposition() is not None or not valid_point(position):
            return None
        matches = [l["position"] for l in labels if isinstance(l,dict)
                 and clean(l.get("text"))=="место добычи руды" and valid_point(l.get("position"))
                 and math.dist(position,l["position"])<=25 and abs(position[2]-l["position"][2])<=3]
        if len(matches) > 1 and valid_point(checkpoint):
            matches = [p for p in matches if math.dist(p, checkpoint) <= 2]
        if len(matches) != 1:
            self.status = "Шахта: ожидание однозначной метки добычи"
            return None
        point = matches[0]
        if math.dist(position, point) <= 0.8:
            self.status = ("Шахта: ожидание интерфейса добычи" if callable(get_state)
                           else "Шахта: нет адаптера живого состояния мини-игры")
            return None
        return self._once("mine_approach", lambda: api.MoveToCoord(*point, mode="walk",
                          stop_on_dialog=True, completion_distance=0.5), "Подход к месту добычи")
