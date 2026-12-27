extends Node

# In-game bridge for the Mini Legends Idle assistant.
#
# This is the "narrowly scoped dispatcher" half of the tool: it owns no
# policy at all.  It listens on a loopback TCP port and exposes a tiny
# command surface so an external program (mli_assistant.py) can read the
# live character state and ask the game's own forge service to dismantle
# items.  Every decision (which items, when, how many) is made outside.
#
# Protocol: one JSON object per line, UTF-8, "\n" terminated.
#   {"cmd":"ping"}
#   {"cmd":"status"}
#   {"cmd":"bag"}
#   {"cmd":"candidates"}
#   {"cmd":"salvage","slots":[6,7,8]}
#   {"cmd":"set","cap":"Common"}
#
# Replies: {"ok":true,...} or {"ok":false,"error":"..."}

const PORT := 8766
const LOG_PATH := "user://live_sync_bridge.log"

var _server: TCPServer = null
var _peers: Array = []
var _hero: Node = null
var _trade_status: Object = null
var _forge: Object = null
var _filter: Object = null
var _cap := "Common"
var _keep_from := "Epic"
var _respect_filter := true
var _combat: Node = null
var _island: Node = null
var _run_active := false
var _run_seen := false
var _run_clears := 0
var _run_defeats := 0
var _run_stage := 0
var _last_signal := ""
var _pending_stage := 0
var _pending_step := 0
var _pending_at := 0
var _paused := false
var _stop_requested := false
var _pending_mode := ""
var _forge_craft_step := 0
var _forge_craft_at := 0
var _forge_craft_recipe := ""
var _forge_craft_opened := false
var _forge_craft_retries := 0
var _log_f: FileAccess = null
var _last_error := ""


func _ready() -> void:
	_upgrade_jobs.clear()
	_log("=== bridge starting on 127.0.0.1:%d ===" % PORT)
	_server = TCPServer.new()
	var err := _server.listen(PORT, "127.0.0.1")
	if err != OK:
		_last_error = "listen failed: %d" % err
		_log(_last_error)
	else:
		_log("listening")
	set_process(true)


func _log(msg: String) -> void:
	var line := "[%s] %s" % [Time.get_time_string_from_system(), msg]
	print(line)
	if _log_f == null:
		_log_f = FileAccess.open(LOG_PATH, FileAccess.READ_WRITE)
		if _log_f == null:
			_log_f = FileAccess.open(LOG_PATH, FileAccess.WRITE)
	if _log_f:
		if _log_f.get_length() > 1024 * 1024:
			_log_f.close()
			_log_f = FileAccess.open(LOG_PATH, FileAccess.WRITE)
		_log_f.seek_end()
		_log_f.store_line(line)
		_log_f.flush()


# ------------------------------------------------------------------ net

func _process(_delta: float) -> void:
	if _server == null:
		return
	if _pending_stage > 0 or _pending_mode == "boss":
		_try_start_pending()
	_upgrade_tick()
	_forge_craft_tick()
	while _server.is_connection_available():
		var peer := _server.take_connection()
		if peer != null:
			_peers.append({"peer": peer, "buf": ""})
			_log("client connected")
	var alive: Array = []
	for entry in _peers:
		var peer: StreamPeerTCP = entry["peer"]
		if peer.get_status() != StreamPeerTCP.STATUS_CONNECTED:
			continue
		var buf: String = entry["buf"]
		var avail := peer.get_available_bytes()
		if avail > 0:
			var chunk = peer.get_data(avail)
			if chunk[0] == OK:
				buf += (chunk[1] as PackedByteArray).get_string_from_utf8()
		while true:
			var idx := buf.find("\n")
			if idx < 0:
				break
			var line := buf.substr(0, idx)
			buf = buf.substr(idx + 1)
			var reply := _dispatch(line.strip_edges())
			peer.put_data((JSON.stringify(reply) + "\n").to_utf8_buffer())
		entry["buf"] = buf
		alive.append(entry)
	_peers = alive


func _reply(data: Dictionary) -> Dictionary:
	data["ok"] = true
	return data


func _error(msg: String) -> Dictionary:
	return {"ok": false, "error": msg}


func _dispatch(line: String) -> Dictionary:
	if line.is_empty():
		return _error("empty command")
	var req = JSON.parse_string(line)
	if typeof(req) != TYPE_DICTIONARY:
		return _error("bad json")
	var cmd := str(req.get("cmd", ""))
	match cmd:
		"ping":
			return _reply({"pong": true, "loaded": _state_ready(), "error": _last_error})
		"status":
			return _status()
		"bag":
			return _bag()
		"candidates":
			return _candidates(req)
		"museum_keep":
			return _reply({"keep": _museum_keep_ids()})
		"stage":
			return _stage_state()
		"start_stage":
			return _start_stage(req)
		"home":
			return _go_home()
		"boss_route":
			return _boss_route()
		"boss_start":
			return _boss_start()
		"museum_scan":
			return _museum_scan()
		"museum_light":
			return _museum_light(req)
		"museum_upgrade":
			return _museum_upgrade(req)
		"forge":
			return _call_service("res://hero/forge_service.gd", req)
		"forge_craft":
			return _forge_craft(req)
		"autoup":
			return _call_service("res://ui/forge_auto_upgrade.gd", req, false)
		"auto":
			return _set_auto(req)
		"control":
			return _control(req)
		"scriptmethods":
			return _script_methods(req)
		"spawn_profile":
			return _spawn_profile(req)
		"icon_png":
			return _icon_png(req)
		"tex_png":
			return _tex_png(req)
		"callnode":
			return _call_node(req)
		"press_button":
			return _press_button(req)
		"buttons":
			return _buttons()
		"dismiss":
			return _dismiss_welcome()
		"set_stage":
			return _set_stage(req)
		"settings":
			return _settings(req)
		"gear":
			return _gear()
		"trade":
			return _trade_items(req)
		"probe":
			return _probe()
		"storage":
			return _storage_items()
		"extract":
			return _extract(req)
		"methods":
			return _methods()
		"props":
			return _props()
		"tree":
			return _tree(req)
		"texts":
			return _texts(req)
		"node":
			return _node(req)
		"call":
			return _call(req)
		"equip":
			return _equip(req)
		"equip_intent":
			return _equip_intent(req)
		"quote":
			return _quote(req)
		"salvage":
			return _salvage(req)
		"enter":
			return _enter()
		"set":
			return _set(req)
		_:
			return _error("unknown command: %s" % cmd)


# ---------------------------------------------------------------- state

func _state_ready() -> bool:
	if _hero == null or _forge == null:
		var tree := get_tree()
		if tree != null and tree.root != null:
			_hero = tree.root.get_node_or_null("HeroState")
			if _hero != null:
				var fs = load("res://hero/forge_service.gd")
				if fs != null:
					_forge = fs.new()
				var lf = load("res://hero/loot_filter.gd")
				if lf != null:
					_filter = lf.new()
	if _hero == null or _forge == null:
		return false
	return not _instances().is_empty()


func _instances() -> Dictionary:
	if _hero == null:
		return {}
	var inst = _hero.get("item_instances")
	if typeof(inst) == TYPE_DICTIONARY:
		return inst
	return {}


func _inventory() -> Array:
	if _hero == null:
		return []
	var inv = _hero.get("inventory")
	if typeof(inv) == TYPE_ARRAY:
		return inv
	return []


func _bag_cap() -> int:
	if _hero == null:
		return 50
	var pages = _hero.get("backpack_pages")
	if typeof(pages) != TYPE_INT or pages <= 0:
		pages = 2
	return pages * 25


func _filled() -> int:
	var n := 0
	for v in _inventory():
		if str(v) != "":
			n += 1
	return n


func _equipped_ids() -> Dictionary:
	var out := {}
	if _hero == null:
		return out
	var eq = _hero.get("equipment")
	if typeof(eq) == TYPE_DICTIONARY:
		for k in (eq as Dictionary).values():
			out[str(k)] = true
	return out


func _status() -> Dictionary:
	var loaded := _state_ready()
	var bag_used := _filled()
	var bag_cap := _bag_cap()
	var store_used := _storage_filled()
	var store_cap := _storage_cap()
	var total_cap := bag_cap + store_cap
	var occupancy := 0.0
	if total_cap > 0:
		occupancy = float(bag_used + store_used) / float(total_cap)
	var data := {
		"loaded": loaded,
		"bag_used": bag_used,
		"bag_cap": bag_cap,
		"storage_used": store_used,
		"storage_cap": store_cap,
		"occupancy": occupancy,
		"instances": _live_instance_count(),
		"cap": _cap,
	}
	if _hero != null:
		data["gold"] = _hero.get("gold")
		data["level"] = int(_hero.get("level"))
		data["power"] = _total_power()
		data["loot_filter"] = _hero.get("loot_filter_settings")
		data["materials"] = _materials()
	return _reply(data)


func _storage() -> Array:
	if _hero == null:
		return []
	var store = _hero.get("storage")
	if typeof(store) == TYPE_ARRAY:
		return store
	return []


func _storage_filled() -> int:
	var n := 0
	for v in _storage():
		if str(v) != "":
			n += 1
	return n


func _storage_cap() -> int:
	var cap := _storage().size()
	if cap > 0:
		return cap
	return 120


func _materials() -> Dictionary:
	# 按背包+仓库里真实存在的堆叠求和（含 Steam 来源堆叠与全部稀有度）。
	# 旧实现用 forge_hud._available_materials，只统计本地锻造石且漏掉后两档。
	var out := {
		"upgrade_stone_common": 0,
		"upgrade_stone_uncommon": 0,
		"upgrade_stone_rare": 0,
		"upgrade_stone_epic": 0,
		"upgrade_stone_legendary": 0,
	}
	var inst := _instances()
	var ids: Array = []
	ids.append_array(_inventory())
	ids.append_array(_storage())
	for v in ids:
		var id := str(v)
		if id == "" or not inst.has(id):
			continue
		var d = inst[id]
		if typeof(d) != TYPE_DICTIONARY:
			continue
		var dd = d as Dictionary
		var tpl := str(dd.get("template", dd.get("definition_id", "")))
		if not tpl.begins_with("upgrade_stone_"):
			continue
		var qty := int(dd.get("quantity", 1))
		if qty <= 0:
			qty = 1
		out[tpl] = int(out.get(tpl, 0)) + qty
	return out


func _live_instance_count() -> int:
	# item_instances 会残留已分解/已消耗的旧记录，只统计真正在包/仓/装备上的
	var inst := _instances()
	var seen := {}
	for arr in [_inventory(), _storage()]:
		for v in arr:
			var id := str(v)
			if id != "" and inst.has(id):
				seen[id] = true
	if _hero != null:
		var eq = _hero.get("equipment")
		if typeof(eq) == TYPE_DICTIONARY:
			for v in (eq as Dictionary).values():
				var id2 := str(v)
				if id2 != "" and inst.has(id2):
					seen[id2] = true
	return seen.size()


func _find_by_script(suffix: String) -> Node:
	var tree := get_tree()
	if tree == null or tree.root == null:
		return null
	var best: Node = null
	var best_depth := 999999
	var stack: Array = [[tree.root, 0]]
	while stack.size() > 0:
		var entry = stack.pop_back()
		var n: Node = entry[0]
		var depth: int = entry[1]
		var s = n.get_script()
		# the shallowest node wins (the main island, not a sub-scene)
		if s != null and str(s.resource_path).ends_with(suffix) and depth < best_depth:
			best = n
			best_depth = depth
		for c in n.get_children():
			stack.push_back([c, depth + 1])
	return best


func _bag() -> Dictionary:
	var inst := _instances()
	var eq := _equipped_ids()
	var items: Array = []
	var inv := _inventory()
	for i in range(inv.size()):
		var id := str(inv[i])
		if id == "":
			continue
		var d = inst.get(id, {})
		if typeof(d) != TYPE_DICTIONARY:
			continue
		var dd = d as Dictionary
		items.append({
			"slot": i,
			"id": id,
			"rarity": str(dd.get("rarity", "")),
			"rarity_cn": _cn(str(dd.get("rarity", ""))),
			"kind": str(dd.get("slot", "")),
			"kind_cn": _slot_cn(str(dd.get("slot", ""))),
			"name": str(dd.get("name", "")),
			"name_cn": _cn(str(dd.get("name", ""))),
			"template": str(dd.get("template", dd.get("definition_id", ""))),
			"item_level": int(dd.get("item_level", 0)),
			"equipped": eq.has(id),
			"locked": bool(dd.get("dismantle_locked", false)),
			"forge_level": int(dd.get("forge_level", 0)),
			"stellar_level": int(dd.get("stellar_level", 0)),
		})
	return _reply({"items": items})


# Every item the game itself is willing to dismantle, together with the
# rule that made it a candidate.
func _candidates(req: Dictionary) -> Dictionary:
	if not _state_ready():
		return _error("character not loaded")
	var inst := _instances()
	var eq := _equipped_ids()
	var settings = _hero.get("loot_filter_settings")
	var order := {"Common": 0, "Uncommon": 1, "Rare": 2, "Epic": 3, "Legendary": 4, "Excellent": 5}
	# cap 可由请求临时覆盖（公会分解任务可能要求高于默认上限的稀有度）；
	# keep_from（传奇级保留）仍然始终生效，不会被覆盖。
	var cap_name := str(req.get("cap", _cap))
	if not order.has(cap_name):
		return _error("unknown cap")
	var limit := int(order.get(cap_name, 0))
	var keep_rank := int(order.get(_keep_from, 3))
	var museum_keep := _museum_keep_ids()
	var out: Array = []
	var inv := _inventory()
	for i in range(inv.size()):
		var id := str(inv[i])
		if id == "" or not inst.has(id):
			continue
		var v = inst[id]
		if typeof(v) != TYPE_DICTIONARY:
			continue
		var d = v as Dictionary
		var rarity := str(d.get("rarity", ""))
		var kind := str(d.get("slot", ""))
		if rarity == "" or kind == "" or kind == "material":
			continue
		# Steam 来源装备本地分解会返回 invalid（需要游戏内走服务器），不进候选
		if id.begins_with("steam_") or str(d.get("economy_origin", "")) == "server_steam":
			continue
		# legendary and better gear is never touched
		if int(order.get(rarity, 9)) >= keep_rank:
			continue
		if eq.has(id):
			continue
		if bool(d.get("dismantle_locked", false)):
			continue
		if _is_tradeable(d):
			continue
		if _hero.call("item_dismantle_locked", id):
			continue
		if museum_keep.has(id):
			continue        # 博物馆（已开始/可捐的订单）要用，别拆
		if int(d.get("forge_level", 0)) != 0:
			continue
		if int(d.get("stellar_level", 0)) != 0:
			continue
		if int(order.get(rarity, 9)) > limit:
			continue
		var action := ""
		if _respect_filter and typeof(settings) == TYPE_DICTIONARY:
			action = str(_filter.call("action_for", settings, rarity, kind))
			if action != "dismantle":
				continue
		out.append({"slot": i, "id": id, "rarity": rarity, "kind": kind, "action": action})
	return _reply({"candidates": out, "cap": cap_name})


# Slots every character always has.  Anything else (earring_*, wings) is an
# opt-in slot the game only reports once something is worn there.
const BASE_SLOTS := ["weapon", "helmet", "chest", "pants", "boots", "offhand"]


# Equipped gear plus the strongest bag candidate for every slot the character
# can wear.  The game's own combat-power comparison is used for slots that
# already hold an item - that one accounts for level requirements and buffs.
# A slot that is still empty has nothing to compare against, so a candidate is
# ranked by the game's own score (combat_power_details) and flagged as
# empty_slot; without that, a brand-new slot (0.3.23's earring_1) would never
# be scanned at all because equipment only lists worn slots.
func _gear() -> Dictionary:
	if not _state_ready():
		return _error("character not loaded")
	var inst := _instances()
	var equipped = _hero.get("equipment")
	if typeof(equipped) != TYPE_DICTIONARY:
		return _error("no equipment map")
	var eq := equipped as Dictionary
	var player_level := int(_hero.get("level"))
	var ctx = _hero.call("combat_power_context")
	var base_total := 0.0
	if typeof(ctx) == TYPE_DICTIONARY:
		var cur_info = (ctx as Dictionary).get("current", {})
		if typeof(cur_info) == TYPE_DICTIONARY:
			base_total = float((cur_info as Dictionary).get("total", 0.0))
	var bag := _inventory()

	var slots: Array = []
	for slot in eq.keys():
		slots.append(str(slot))
	for i in range(bag.size()):
		var bid := str(bag[i])
		if bid == "" or not inst.has(bid):
			continue
		var bit = inst[bid]
		if typeof(bit) != TYPE_DICTIONARY:
			continue
		var bsl := str((bit as Dictionary).get("slot", ""))
		if bsl == "" or bsl == "material" or bsl == "quest":
			continue
		if not slots.has(bsl):
			slots.append(bsl)
	# 耳环和戒指各能戴两个：物品原始 slot 字段始终是 earring_1 / ring_1，
	# 但第二槽 earring_2 / ring_2 也要参与扫描（即使当前还没戴）
	var has_earring := false
	var has_ring := false
	for s in slots:
		var ss := str(s)
		if ss.begins_with("earring"):
			has_earring = true
		elif ss.begins_with("ring"):
			has_ring = true
	if has_earring:
		for extra in ["earring_1", "earring_2"]:
			if not slots.has(extra):
				slots.append(extra)
	if has_ring:
		for extra in ["ring_1", "ring_2"]:
			if not slots.has(extra):
				slots.append(extra)

	var out: Array = []
	for kind in slots:
		var cur_id := str(eq.get(kind, ""))
		var cur_item = inst.get(cur_id, {})
		var cur_power := base_total if cur_id != "" else 0.0
		var cur_name := ""
		if typeof(cur_item) == TYPE_DICTIONARY:
			cur_name = _cn(str((cur_item as Dictionary).get("name", "")))
		var empty_slot := cur_id == ""
		var best := {}
		var best_delta := 0.0
		for i in range(bag.size()):
			var id := str(bag[i])
			if id == "" or id == cur_id or not inst.has(id):
				continue
			var item = inst[id]
			if typeof(item) != TYPE_DICTIONARY:
				continue
			var d := item as Dictionary
			var item_slot := str(d.get("slot", ""))
			# 饰品物品原始 slot 固定为 earring_1/ring_1，但同一件饰品可以
			# 戴到 earring_1/earring_2（或 ring_1/ring_2）任意空槽/弱槽
			if kind.begins_with("earring"):
				if not item_slot.begins_with("earring"):
					continue
			elif kind.begins_with("ring"):
				if not item_slot.begins_with("ring"):
					continue
			elif item_slot != kind:
				continue
			if bool(d.get("dismantle_locked", false)):
				continue
			if _is_tradeable(d):
				continue
			if not _hero.call("meets_equipment_level", int(d.get("required_level", 0))):
				continue
			var req_class := str(d.get("required_class", ""))
			if req_class != "" and req_class != _hero_class():
				continue
			if not BASE_SLOTS.has(kind) and not bool(_hero.call("can_equip_accessory", item, kind)):
				continue
			var scmp := _slot_compare(item, kind, ctx, base_total)
			if scmp.is_empty():
				continue
			var delta := float(scmp.get("delta", 0.0))
			if delta > best_delta:
				best_delta = delta
				best = {"slot": i, "id": id, "power": float(scmp.get("total", 0.0)),
						"delta": delta, "rarity": str(d.get("rarity", "")),
						"rarity_cn": _cn(str(d.get("rarity", ""))),
						"name": str(d.get("name", "")),
						"name_cn": _cn(str(d.get("name", ""))),
						"empty_slot": empty_slot}
		out.append({
			"kind": kind,
			"kind_cn": _slot_cn(kind),
			"equipped_id": cur_id,
			"equipped_name": cur_name,
			"equipped_power": cur_power,
			"empty_slot": empty_slot,
			"candidate": best,
			"gain": best_delta,
		})
	return _reply({"gear": out})


# The game ships a zh_CN translation: tr() turns item names / slots / rarities
# into Chinese and returns the input unchanged when there is no entry, so
# internal ids (drop_1892 " steam_2452... ") stay as they are.
# Slot names need a little more than tr(): "ring_1" translates to "戒指_1" and
# "earring" is not in the game's table at all, so the numeric suffix and the
# couple of missing words are handled here.
const SLOT_CN := {"earring": "耳环", "ring": "戒指", "wings": "翅膀"}


func _slot_cn(slot: String) -> String:
	if slot == "":
		return ""
	var direct := tr(slot)
	if direct != "" and direct != slot:
		return direct.replace("_", " ")
	var base := slot
	var suffix := ""
	var cut := base.rfind("_")
	if cut > 0:
		var tail := base.substr(cut + 1)
		if tail.is_valid_int():
			base = base.substr(0, cut)
			suffix = " " + tail
	if SLOT_CN.has(base):
		return str(SLOT_CN[base]) + suffix
	var t := tr(base)
	if t != "" and t != base:
		return t + suffix
	return slot


func _cn(text: String) -> String:
	if text == "":
		return ""
	var out := tr(text)
	if out == "":
		return text
	return out


# 当前角色的职业（warrior / archer / mage），用于过滤带 required_class 的装备
func _hero_class() -> String:
	if _hero == null:
		return ""
	var ch = _hero.get("character")
	if typeof(ch) == TYPE_DICTIONARY:
		return str((ch as Dictionary).get("class", ""))
	return ""


# The game's own answer to "can this be traded?" - the exact caption its item
# tooltip shows.  res://ui/inventory/trade_status.gd hard-codes English text
# (it is not run through tr()), so matching it is stable across locales:
#   "(tradeable)" / "(not tradeable)" / "(demo market only)" / "Personal use"
func _trade_caption(item) -> String:
	if typeof(item) != TYPE_DICTIONARY:
		return ""
	if _trade_status == null:
		var scr = load("res://ui/inventory/trade_status.gd")
		if scr != null:
			_trade_status = scr.new()
	if _trade_status == null:
		return ""
	return str(_trade_status.call("caption", item))


# The tradeable decision, with the reason, so the outside program (and the
# player) can see why a piece of gear was skipped.
#
# Signals, strongest first:
#   1. the game's own tooltip caption (materials say "(not tradeable)")
#   2. an explicit marketable/tradeable flag on the instance
#   3. a non-local economy origin with no lock flag set  -> Steam-side item
# Anything from a local drop is personal use and never protected.
func _trade_state(item) -> Dictionary:
	if typeof(item) != TYPE_DICTIONARY:
		return {"tradeable": false, "reason": "not-an-item"}
	var d := item as Dictionary
	var cap := _trade_caption(d)
	if cap.find("(not tradeable)") >= 0:
		return {"tradeable": false, "reason": cap}
	if cap.find("(tradeable)") >= 0:
		return {"tradeable": true, "reason": cap}
	if bool(d.get("marketable", false)):
		return {"tradeable": true, "reason": "marketable"}
	if bool(d.get("tradeable", false)):
		return {"tradeable": true, "reason": "tradeable flag"}
	var origin := str(d.get("economy_origin", ""))
	if origin != "" and not origin.begins_with("local"):
		for k in ["bound", "guild_bound", "revoked", "commerce_blocked",
				"trade_pending", "trade_locked", "integrity_locked",
				"auction_pending", "steam_resale_locked", "sealed"]:
			if bool(d.get(k, false)):
				return {"tradeable": false, "reason": "locked:%s" % k}
		if d.has("revealed") and not bool(d.get("revealed", true)):
			return {"tradeable": false, "reason": "not-revealed"}
		return {"tradeable": true, "reason": "origin:%s" % origin}
	return {"tradeable": false, "reason": "local"}


# Never block normal play on an unknown answer.
func _is_tradeable(item) -> bool:
	return bool(_trade_state(item).get("tradeable", false))


# Per-bag-item trade state plus the player-market offer flag.
func _trade_items(req: Dictionary) -> Dictionary:
	if not _state_ready():
		return _error("character not loaded")
	var inst := _instances()
	var bag := _inventory()
	var market := get_node_or_null("/root/DemoMarket")
	var want := {}
	var only = req.get("slots", [])
	if typeof(only) == TYPE_ARRAY:
		for s in only:
			want[int(s)] = true
	var out: Array = []
	for i in range(bag.size()):
		var id := str(bag[i])
		if id == "" or not inst.has(id):
			continue
		if not want.is_empty() and not want.has(i):
			continue
		var it = inst[id]
		if typeof(it) != TYPE_DICTIONARY:
			continue
		var d := it as Dictionary
		var cap := _trade_caption(d)
		var tstate := _trade_state(d)
		var tradeable := bool(tstate.get("tradeable", false))
		var offer := false
		if market != null and market.has_method("can_offer"):
			offer = bool(market.call("can_offer", it))
		out.append({
			"slot": i,
			"id": id,
			"name": str(d.get("name", "")),
			"name_cn": _cn(str(d.get("name", ""))),
			"kind": str(d.get("slot", "")),
			"kind_cn": _slot_cn(str(d.get("slot", ""))),
			"rarity": str(d.get("rarity", "")),
			"rarity_cn": _cn(str(d.get("rarity", ""))),
			"tradeable": tradeable,
			"caption": cap,
			"reason": str(tstate.get("reason", "")),
			"can_offer": offer,
		})
	var sess := false
	if market != null and market.has_method("has_session"):
		sess = bool(market.call("has_session"))
	return _reply({"items": out, "has_session": sess})


func _compare(item, kind: String, ctx) -> Dictionary:
	if typeof(item) != TYPE_DICTIONARY:
		return {}
	var view = _hero.call("effective_item_view", item)
	if view == null:
		view = item
	var cmp = _hero.call("combat_power_comparison", view, ctx)
	if typeof(cmp) == TYPE_DICTIONARY:
		return cmp
	return {}


# Per-slot comparison: combat_power_comparison() picks the best accessory
# slot automatically, so comparing an earring for both earring_1 and
# earring_2 reported the same gain on both slots. combat_power_details(view,
# slot) evaluates replacing exactly that slot.
func _slot_compare(item, kind: String, ctx, base_total: float) -> Dictionary:
	if typeof(item) != TYPE_DICTIONARY:
		return {}
	var view = _hero.call("effective_item_view", item)
	if view == null:
		view = item
	var det = _hero.call("combat_power_details", view, kind)
	if typeof(det) != TYPE_DICTIONARY:
		return {}
	var total := float((det as Dictionary).get("total", 0.0))
	return {"delta": total - base_total, "slot": kind, "total": total}


# Temporary introspection helper: dumps the signatures of the game scripts
# that own equipping and combat power.
func _probe() -> Dictionary:
	var out := {}
	var scr = _hero.get_script() if _hero != null else null
	if scr != null:
		var lines: Array = []
		for m in scr.get_script_method_list():
			var nm := str(m.get("name", ""))
			if nm.findn("equip") < 0 and nm.findn("power") < 0 and nm.findn("combat") < 0 \
					and nm.findn("slot") < 0 and nm.findn("gear") < 0:
				continue
			var args: Array = []
			for a in m.get("args", []):
				args.append("%s:%s" % [str(a.get("name", "")), str(a.get("type", ""))])
			lines.append("%s(%s)" % [nm, ", ".join(args)])
		out["hero"] = lines
	for path in ["res://network/equipment_intents.gd", "res://hero/forge_service.gd"]:
		var s = load(path)
		if s == null:
			continue
		var lines2: Array = []
		for m in s.get_script_method_list():
			var nm := str(m.get("name", ""))
			if nm.findn("equip") < 0 and nm.findn("submit") < 0 and nm.findn("apply") < 0 \
					and nm.findn("intent") < 0 and nm.findn("instance") < 0:
				continue
			var args2: Array = []
			for a in m.get("args", []):
				args2.append("%s:%s" % [str(a.get("name", "")), str(a.get("type", ""))])
			lines2.append("%s(%s)" % [nm, ", ".join(args2)])
		out[path] = lines2

	# which reference shape identifies a storage slot?
	var store := _storage()
	var store_refs := {}
	for i in range(store.size()):
		var sid := str(store[i])
		if sid == "":
			continue
		for shape in [{"storage": i}, {"storage": i, "index": i}, {"storage_index": i},
					  {"storage_slot": i}, {"tab": 0, "index": i}, {"index": i}]:
			var got = _forge.call("item_id", _hero, shape)
			if str(got) != "":
				store_refs[str(shape)] = str(got)
		if not store_refs.is_empty():
			break
	out["storage_ref_shapes"] = store_refs
	return _reply(out)


# Equip a bag item over the currently worn one.  Same call the inventory
# UI makes when the player presses "装备".
func _equip(req: Dictionary) -> Dictionary:
	if not _state_ready():
		return _error("character not loaded")
	var index = req.get("index", -1)
	if typeof(index) == TYPE_FLOAT:
		index = int(index)
	var kind := str(req.get("kind", req.get("target_slot", "")))
	if typeof(index) != TYPE_INT or index < 0:
		return _error("index must be a non-negative int")
	if kind == "":
		return _error("kind is required")
	var before := _hero.get("equipment")
	var before_id := ""
	if typeof(before) == TYPE_DICTIONARY:
		before_id = str((before as Dictionary).get(kind, ""))
	_log("equip index=%d kind=%s (was %s)" % [index, kind, before_id])
	var res = _hero.call("equip", index, kind)
	var after := _hero.get("equipment")
	var after_id := ""
	if typeof(after) == TYPE_DICTIONARY:
		after_id = str((after as Dictionary).get(kind, ""))
	_log("equip result=%s now=%s" % [str(res).substr(0, 200), after_id])
	return _reply({"result": res, "kind": kind, "before": before_id, "after": after_id})


# Equip through the game's EquipmentIntents service (the path the inventory
# UI uses when a registered / Steam-origin item is being replaced).
func _equip_intent(req: Dictionary) -> Dictionary:
	if not _state_ready():
		return _error("character not loaded")
	var node = _find_by_script("equipment_intents.gd")
	if node == null:
		return _error("EquipmentIntents not found")
	var action := str(req.get("action", "equip"))
	var item_id := str(req.get("id", ""))
	var replacement := str(req.get("replacement_id", ""))
	var out := {}
	for fn in ["eligible", "protects"]:
		if node.has_method(fn) and item_id != "":
			out[fn] = node.call(fn, _hero, item_id)
	if bool(req.get("probe", false)):
		return _reply(out)
	var res = node.call("submit", _hero, action, item_id, replacement)
	_log("equip intent %s id=%s repl=%s -> %s" % [action, item_id, replacement, str(res).substr(0, 160)])
	out["result"] = res
	return _reply(out)


# Read-only quote for arbitrary reference shapes (used to discover how a
# storage slot has to be addressed).
func _quote(req: Dictionary) -> Dictionary:
	if not _state_ready():
		return _error("character not loaded")
	var raw = req.get("refs", [])
	if typeof(raw) != TYPE_ARRAY or raw.is_empty():
		return _error("refs must be a non-empty array")
	var q = _forge.call("dismantle_quote", _hero, raw)
	return _reply({"quote": q})


# Items sitting in the storage tabs.
func _storage_items() -> Dictionary:
	if not _state_ready():
		return _error("character not loaded")
	var inst := _instances()
	var out: Array = []
	var store := _storage()
	for i in range(store.size()):
		var id := str(store[i])
		if id == "" or not inst.has(id):
			continue
		var d = inst[id]
		if typeof(d) != TYPE_DICTIONARY:
			continue
		var dd = d as Dictionary
		out.append({
			"slot": i,
			"id": id,
			"rarity": str(dd.get("rarity", "")),
			"rarity_cn": _cn(str(dd.get("rarity", ""))),
			"kind": str(dd.get("slot", "")),
			"kind_cn": _slot_cn(str(dd.get("slot", ""))),
			"name": str(dd.get("name", "")),
			"name_cn": _cn(str(dd.get("name", ""))),
			"template": str(dd.get("template", dd.get("definition_id", ""))),
			"item_level": int(dd.get("item_level", 0)),
			"locked": bool(dd.get("dismantle_locked", false)),
		})
	return _reply({"items": out})


# The extraction service works on item ids instead of slot references; it is
# the path the storage panel uses.
func _extract(req: Dictionary) -> Dictionary:
	if not _state_ready():
		return _error("character not loaded")
	var id := str(req.get("id", ""))
	if id == "":
		return _error("id is required")
	var svc = load("res://hero/forge_extraction.gd")
	if svc == null:
		return _error("forge_extraction not available")
	var ex = svc.new()
	var info := {}
	var action = ex.call("action_for", _hero, id)
	info["action_for"] = action
	info["can_extract_local"] = ex.call("can_extract_local", _hero, id)
	var item = _instances().get(id, {})
	if typeof(item) == TYPE_DICTIONARY:
		info["quote"] = ex.call("quote", item)
	if bool(req.get("do", false)):
		var res = ex.call("extract_local", _hero, id)
		info["result"] = res
		_log("extract %s -> %s" % [id, str(res).substr(0, 200)])
	return _reply(info)


# Full method list of the HeroState singleton (name + argument names/types).
func _methods() -> Dictionary:
	if _hero == null:
		return _error("no state")
	var scr = _hero.get_script()
	if scr == null:
		return _error("no script")
	var lines: Array = []
	for m in scr.get_script_method_list():
		var args: Array = []
		for a in m.get("args", []):
			args.append("%s:%s" % [str(a.get("name", "")), str(a.get("type", ""))])
		lines.append("%s(%s)" % [m.get("name", ""), ", ".join(args)])
	return _reply({"methods": lines})


# All script properties with their current values.
func _props() -> Dictionary:
	if _hero == null:
		return _error("no state")
	var out := {}
	for p in _hero.get_property_list():
		var pn := str(p.get("name", ""))
		if pn == "" or pn.begins_with("script") or pn.begins_with("_"):
			continue
		var v = _hero.get(pn)
		var t := typeof(v)
		if t == TYPE_DICTIONARY or t == TYPE_ARRAY or t == TYPE_STRING \
				or t == TYPE_INT or t == TYPE_FLOAT or t == TYPE_BOOL:
			out[pn] = v
	return _reply({"props": out})


# Read or write a property of any node in the tree (by node path).
func _node(req: Dictionary) -> Dictionary:
	var path := str(req.get("path", ""))
	if path == "":
		return _error("path is required")
	var n := get_node_or_null(path)
	if n == null:
		return _error("no such node: %s" % path)
	var out := {"path": path, "class": n.get_class()}
	if req.has("prop"):
		var prop := str(req.get("prop"))
		if not (prop in n):
			return _error("no such property: %s" % prop)
		if req.has("value"):
			n.set(prop, req.get("value"))
			out["value"] = n.get(prop)
			_log("node %s.%s = %s" % [path, prop, str(req.get("value"))])
		else:
			out["value"] = n.get(prop)
		return _reply(out)
	# dump every script property of the node
	var props := {}
	for p in n.get_property_list():
		var pn := str(p.get("name", ""))
		if pn == "" or pn.begins_with("script") or pn.begins_with("_"):
			continue
		var v = n.get(pn)
		var t := typeof(v)
		if t == TYPE_DICTIONARY or t == TYPE_ARRAY or t == TYPE_STRING \
				or t == TYPE_INT or t == TYPE_FLOAT or t == TYPE_BOOL:
			props[pn] = v
	out["props"] = props
	return _reply(out)


# Read-only: collect visible text controls under a node (default root).
# Used to read the training dummy's DPS readout without touching its state.
func _texts(req: Dictionary) -> Dictionary:
	var path := str(req.get("path", ""))
	var start: Node = get_tree().root
	if path != "":
		start = get_node_or_null(path)
		if start == null:
			return _error("no such node: %s" % path)
	var need := str(req.get("filter", "")).to_lower()
	var out: Array = []
	var stack: Array = [start]
	while stack.size() > 0 and out.size() < 400:
		var n: Node = stack.pop_back()
		if "text" in n:
			var txt := str(n.get("text"))
			if txt != "" and (need == "" or txt.to_lower().find(need) >= 0):
				out.append({"path": str(n.get_path()), "class": n.get_class(),
					"text": txt, "visible": bool(n.get("visible"))})
		for c in n.get_children():
			stack.push_back(c)
	return _reply({"texts": out})


# Scan the live scene tree for scripts whose methods or signals match a
# pattern.  Used to locate the death / stage-advance handlers.
func _tree(req: Dictionary) -> Dictionary:
	var pattern := str(req.get("pattern", "")).to_lower()
	var depth_limit := int(req.get("depth", 8))
	var hits: Array = []
	var stack: Array = [[get_tree().root, 0]]
	while stack.size() > 0:
		var entry = stack.pop_back()
		var n: Node = entry[0]
		var depth: int = entry[1]
		var scr = n.get_script()
		if scr != null:
			var names: Array = []
			for m in scr.get_script_method_list():
				var nm := str(m.get("name", ""))
				if pattern == "" or nm.to_lower().find(pattern) >= 0:
					names.append(nm)
			var sigs: Array = []
			for s in n.get_signal_list():
				var sn := str(s.get("name", ""))
				if pattern == "" or sn.to_lower().find(pattern) >= 0:
					sigs.append(sn)
			if not names.is_empty() or not sigs.is_empty():
				hits.append({
					"path": str(n.get_path()),
					"script": str(scr.resource_path),
					"methods": names,
					"signals": sigs,
				})
		if depth < depth_limit:
			for c in n.get_children():
				stack.push_back([c, depth + 1])
	return _reply({"hits": hits})


# Call any HeroState method by name.  Used to discover the exact stage /
# combat-power API without rebuilding the pack for every experiment.
func _call(req: Dictionary) -> Dictionary:
	if not _state_ready():
		return _error("character not loaded")
	var name := str(req.get("method", ""))
	if name == "":
		return _error("method is required")
	if not _hero.has_method(name):
		return _error("no such method: %s" % name)
	var args = req.get("args", [])
	if typeof(args) != TYPE_ARRAY:
		return _error("args must be an array")
	var call_args: Array = []
	for a in args:
		call_args.append(a)
	var res = _hero.callv(name, call_args)
	return _reply({"result": res})


func _salvage(req: Dictionary) -> Dictionary:
	if not _state_ready():
		return _error("character not loaded")
	var raw = req.get("slots", [])
	if typeof(raw) != TYPE_ARRAY:
		return _error("slots must be an array")
	var refs: Array = []
	for s in raw:
		if typeof(s) == TYPE_INT:
			refs.append({"inventory": s})
		elif typeof(s) == TYPE_FLOAT and s == int(s):
			refs.append({"inventory": int(s)})
	if refs.is_empty():
		return _error("no slots")
	var quote = _forge.call("dismantle_quote", _hero, refs)
	var res = _forge.call("dismantle_many", _hero, refs)
	_log("salvage slots=%s -> %s" % [str(raw), str(res).substr(0, 200)])
	return _reply({"result": res, "quote": quote, "bag_used": _filled()})


func _set(req: Dictionary) -> Dictionary:
	var order := {"Common": 0, "Uncommon": 1, "Rare": 2, "Epic": 3, "Legendary": 4, "Excellent": 5}
	var cap := str(req.get("cap", ""))
	if cap != "":
		if not order.has(cap):
			return _error("unknown cap")
		_cap = cap
	var keep := str(req.get("keep_from", ""))
	if keep != "":
		if not order.has(keep):
			return _error("unknown keep_from")
		_keep_from = keep
	if req.has("respect_filter"):
		_respect_filter = bool(req.get("respect_filter"))
	return _reply({"cap": _cap, "keep_from": _keep_from, "respect_filter": _respect_filter})


# --------------------------------------------------------------- control

# Pause / resume flag plus the request to shut the assistant down.  The
# player can flip the pause straight from the game (F7) or from the panel.
func _control(req: Dictionary) -> Dictionary:
	if req.has("paused"):
		_paused = bool(req.get("paused"))
		_log("paused=%s" % str(_paused))
	if req.has("stop"):
		_stop_requested = bool(req.get("stop"))
		_log("stop requested=%s" % str(_stop_requested))
	if req.has("clear_stop"):
		_stop_requested = false
		_log("stop flag cleared")
	return _reply({"paused": _paused, "stop": _stop_requested})


func _unhandled_input(event: InputEvent) -> void:
	if not event is InputEventKey:
		return
	var k := event as InputEventKey
	if not k.pressed or k.echo:
		return
	if k.keycode == KEY_F7:
		_paused = not _paused
		_log("paused=%s (F7)" % str(_paused))
	elif k.keycode == KEY_F6:
		_stop_requested = true
		_log("stop requested (F6)")


# The game's own adventure controller - the official entry points.
func _flow() -> Node:
	return _find_by_script("adventure_flow.gd")


# Start a stage through the game's own flow controller.
func _explore(stage: int) -> bool:
	var flow = _flow()
	if flow == null:
		return false
	if not flow.has_method("explore"):
		return false
	flow.call("explore", stage, true)
	return true


# Send the character home: it stops fighting, the player is in control.
func _go_home() -> Dictionary:
	var flow = _flow()
	if flow == null:
		return _error("adventure_flow not found")
	if flow.has_method("return_home"):
		flow.call("return_home")
		_log("character sent home (auto combat stopped)")
		return _reply({"home": true, "active_level": _active_level()})
	return _error("return_home not available")


# The rotating boss route ("首领巡回").  The map knows which boss stages are
# up right now; the flow controller keeps the caption ("首领 1 / 3").
func _boss_route() -> Dictionary:
	var map = _find_by_script("adventure_map.gd")
	if map == null:
		return _error("adventure_map not found")
	var stages = map.call("_available_boss_route")
	var caption := ""
	var flow = _flow()
	if flow != null and flow.has_method("boss_route_caption"):
		caption = str(flow.call("boss_route_caption"))
	var in_route := false
	var parts := caption.split("/")
	if parts.size() == 2 and parts[1].strip_edges().is_valid_int() and int(parts[1].strip_edges()) > 0:
		in_route = true
	return _reply({"available": stages, "caption": caption, "in_route": in_route})


# Start the boss route through the game's own UI flow:
# return home -> open map -> open the boss preview -> press "Start route".
func _boss_start() -> Dictionary:
	var map = _find_by_script("adventure_map.gd")
	if map == null:
		return _error("adventure_map not found")
	var stages = map.call("_available_boss_route")
	if typeof(stages) != TYPE_ARRAY or stages.is_empty():
		return _error("no boss route available")
	_pending_mode = "boss"
	_pending_stage = 0
	_pending_step = 0
	_pending_at = Time.get_ticks_msec()
	return _reply({"ok": true, "started": false, "queued": true, "stages": stages})


func _try_start_boss() -> void:
	var map = _find_by_script("adventure_map.gd")
	if map == null:
		_pending_mode = ""
		return
	if _pending_step == 0:
		if _active_level() > 0:
			var flow = _flow()
			if flow != null and flow.has_method("return_home"):
				flow.call("return_home")
				_log("boss route: returning home first")
			_pending_step = 1
			return
		_pending_step = 1
		return
	if _pending_step == 1:
		map.call("open")
		_pending_step = 2
		return
	if _pending_step == 2:
		map.call("_boss_route_pressed")
		_pending_step = 3
		return
	if _pending_step == 3:
		var pressed := _press_button({"contains": ["Start route"]})
		_pending_mode = ""
		_pending_step = 0
		if not pressed.get("pressed").is_empty():
			_log("boss route started: %s" % str(pressed.get("pressed")))
		else:
			_log("boss route: Start route button not available")


# Upgrade the gear a museum exhibit needs, then light it up.  The cost of an
# upgrade is read from the game's own estimator, so the budget is enforced
# against real numbers.
func _museum_upgrade(req: Dictionary) -> Dictionary:
	if not _state_ready():
		return _error("character not loaded")
	var max_gold := float(req.get("max_gold", 50000.0))
	var max_stones := float(req.get("max_stones", 60.0))
	var max_items := int(req.get("max_items", 1))
	var dry := bool(req.get("dry_run", false))
	var ctx = _hero.call("museum_candidate_context")
	if typeof(ctx) != TYPE_DICTIONARY:
		return _error("no museum context")
	var by_template = (ctx as Dictionary).get("by_template", {})
	var orders := _load_museum_orders()
	var opps: Array = []
	for o in orders:
		var od = o as Dictionary
		var oid := str(od.get("id", ""))
		if oid == "" or _museum_done.has(oid):
			continue
		if _museum_pending_at.has(oid) and Time.get_ticks_msec() < int(_museum_pending_at[oid]):
			continue            # 刚提交待服务器确认，避免重复提交
		var reqs = od.get("requirements", [])
		if typeof(reqs) != TYPE_ARRAY or (reqs as Array).is_empty():
			continue
		# an exhibit needs EVERY requirement satisfied, each one by several items
		var plan: Array = []
		var total_gold := 0.0
		var total_stones := 0.0
		var ok := true
		for rq in reqs:
			var rqd = rq as Dictionary
			var tpl := str(rqd.get("template", ""))
			var qty := maxi(1, int(rqd.get("quantity", 1)))
			var target := int(rqd.get("min_upgrade", 0))
			var lst = (by_template as Dictionary).get(tpl, []) if typeof(by_template) == TYPE_DICTIONARY else []
			if typeof(lst) != TYPE_ARRAY:
				ok = false
				break
			var picked := 0
			var req_rank := _rarity_rank(str(rqd.get("rarity", "Common")))
			var costs: Array = []
			for e in lst:
				var ed = e as Dictionary
				var raw = ed.get("item", {})
				if typeof(raw) != TYPE_DICTIONARY:
					continue
				var rraw = raw as Dictionary
				if int(rraw.get("item_level", 0)) < int(rqd.get("min_level", 0)):
					continue
				# the exhibit demands at least this rarity
				if _rarity_rank(str(rraw.get("rarity", "Common"))) < req_rank:
					continue
				var est = _estimate_upgrade(rraw, target)
				if typeof(est) != TYPE_DICTIONARY or est.is_empty():
					continue
				var mn = est.get("minimum", {})
				if typeof(mn) != TYPE_DICTIONARY:
					continue
				var gold := float(mn.get("gold", 0.0))
				var stones := 0.0
				for k in mn:
					if k != "gold":
						stones += float(mn[k])
				costs.append({
					"item_id": str(ed.get("id", "")),
					"location": str(ed.get("location", "inventory")),
					"index": int(ed.get("index", 0)),
					"target": target, "gold": gold, "stones": stones, "raw": rraw,
					"requirement": str(rqd.get("id", "")),
				})
			# cheapest first, so the budget buys the most
			costs.sort_custom(func(a, b): return float(a["gold"]) < float(b["gold"]))
			for c in costs:
				if picked >= qty:
					break
				plan.append(c)
				total_gold += float(c["gold"])
				total_stones += float(c["stones"])
				picked += 1
			if picked < qty:
				ok = false
				break
		if not ok or plan.is_empty():
			continue
		var reward = od.get("reward", {})
		var score := 0.0
		if typeof(reward) == TYPE_DICTIONARY:
			for k in reward:
				var v = (reward as Dictionary)[k]
				if typeof(v) == TYPE_FLOAT or typeof(v) == TYPE_INT:
					score += float(v)
		var roi: float = float(score) / maxf(total_gold, 1.0)
		opps.append({
			"order": oid, "name": str(od.get("name", "")), "tier": str(od.get("tier", "")),
			"plan": plan, "gold": total_gold, "stones": total_stones,
			"score": score, "roi": roi,
		})
	opps.sort_custom(func(a, b): return float(a["roi"]) > float(b["roi"]))

	var spent_gold := 0.0
	var spent_stones := 0.0
	var done: Array = []
	var skipped: Array = []
	for op in opps:
		if done.size() >= max_items:
			break
		if spent_gold + float(op["gold"]) > max_gold:
			skipped.append({"order": op["order"], "reason": "gold budget", "gold": op["gold"]})
			continue
		if spent_stones + float(op["stones"]) > max_stones:
			skipped.append({"order": op["order"], "reason": "stone budget", "stones": op["stones"]})
			continue
		if dry:
			done.append({"order": op["order"], "name": op["name"], "items": (op["plan"] as Array).size(),
					"gold": op["gold"], "stones": op["stones"], "plan": op["plan"]})
			spent_gold += float(op["gold"])
			spent_stones += float(op["stones"])
			continue
		var results: Array = []
		for step in op["plan"]:
			results.append({
				"item_id": step.get("item_id", ""),
				"location": step.get("location", ""),
				"target": step.get("target", 0),
				"gold": step.get("gold", 0),
				"stones": step.get("stones", 0),
			})
		done.append({"order": op["order"], "name": op["name"], "items": (op["plan"] as Array).size(),
				"gold": op["gold"], "stones": op["stones"], "result": results,
				"note": "游戏未开放仓库物品的自动强化接口，此处仅给出花费清单"})
		spent_gold += float(op["gold"])
		spent_stones += float(op["stones"])
		_log("museum upgrade %s (%s): %d 件 目标强化 -> 花费 %d 金/%.0f 石" %
				[op["order"], op["name"], (op["plan"] as Array).size(), int(op["gold"]), float(op["stones"])])
	return _reply({"done": done, "skipped": skipped, "spent_gold": spent_gold, "spent_stones": spent_stones})


# Is a combat run actually in progress?  After a clear the stage stays
# selected, so the stage number alone would say "running" forever.
func _is_running() -> bool:
	# 不在关卡里（城镇/回城/加载超时退回岛屿）绝不能因为旧的 _run_active
	# 标记仍为 true 而误判“正在打”。
	if _active_level() <= 0:
		return false
	if _run_active:
		return true
	if _run_seen:
		return false
	return true


func _rarity_rank(name: String) -> int:
	match name:
		"Common": return 0
		"Uncommon": return 1
		"Rare": return 2
		"Epic": return 3
		"Legendary": return 4
		"Excellent": return 5
	return 0


func _estimate_upgrade(raw, target: int) -> Dictionary:
	var scr = load("res://ui/forge_auto_upgrade.gd")
	if scr == null:
		return {}
	var obj = scr.new()
	if not obj.has_method("estimate"):
		return {}
	var res = obj.call("estimate", raw, target, 0)
	if typeof(res) == TYPE_DICTIONARY:
		return res
	return {}


# Use the game's own auto-upgrade flow (it was built for exactly this:
# museum order + requirement + target level).
func _run_upgrade(step: Dictionary, op: Dictionary = {}) -> Variant:
	# The UI driven auto-upgrade (forge_auto_upgrade) needs a real UI owner and
	# crashes when driven from a plain autoload, so we drive the service
	# directly: one level per request, waiting for the server each time.
	# The game's own auto-upgrade only works from its UI flow; driving it from
	# an autoload crashes the game, and the service level call is a no-op for
	# items that live in the storage.  So we only report what it would cost.
	return {
		"item_id": str(step.get("item_id", "")),
		"location": str(step.get("location", "inventory")),
		"target": int(step.get("target", 0)),
		"gold": float(step.get("gold", 0.0)),
		"stones": float(step.get("stones", 0.0)),
		"executed": false,
	}


# Advance one upgrade job by one level (requests are seconds apart so the
# server can answer in between).
func _upgrade_job_step(job: Dictionary) -> Variant:
	var loc := str(job.get("location", "inventory"))
	var idx := int(job.get("index", 0))
	var ref := {"inventory": idx}
	if loc == "storage":
		ref = {"storage": idx}
	var scr = load("res://hero/forge_service.gd")
	if scr == null:
		return "forge_service not available"
	var svc = scr.new()
	if not svc.has_method("pay_and_upgrade"):
		return "no pay_and_upgrade"
	job["attempts"] = int(job.get("attempts", 0)) + 1
	if int(job["attempts"]) > 15:
		_upgrade_jobs.erase(job)
		return "too many attempts"
	var res = svc.call("pay_and_upgrade", _hero, ref, false)
	# is the target reached yet?
	var est = _estimate_upgrade(job.get("raw", {}), int(job.get("target", 0)))
	var done := false
	if typeof(est) == TYPE_DICTIONARY and not est.is_empty():
		var mn = est.get("minimum", {})
		if typeof(mn) == TYPE_DICTIONARY and float(mn.get("gold", 0.0)) <= 0.0:
			done = true
	if done:
		_upgrade_jobs.erase(job)
	_log("upgrade %s (%s) +1 -> %s" % [job.get("item_id"), job.get("location"), str(res).substr(0, 100)])
	return res


# Run the pending upgrade queue (one request at a time).
func _upgrade_tick() -> void:
	if _upgrade_jobs.is_empty():
		return
	var now := Time.get_ticks_msec()
	if now - _upgrade_last < 3000:
		return
	_upgrade_last = now
	var job: Dictionary = _upgrade_jobs[0]
	_upgrade_job_step(job)


# Craft a recipe through the game's own Forge crafting catalog UI node.
# forge_hud.open() builds the catalog a few frames later, so this runs as a
# tiny state machine driven by _forge_craft_tick() in _process() and replies
# immediately (caller polls the material count).  The catalog's _choose() +
# _perform() is the exact path the Craft button uses.
func _forge_craft(req: Dictionary) -> Dictionary:
	if not _state_ready():
		return _error("character not loaded")
	if _forge_craft_step != 0:
		return _error("forge craft already in progress")
	var recipe := str(req.get("recipe", ""))
	if recipe == "":
		return _error("recipe is required")
	var hud = _find_by_script("forge_hud.gd")
	if hud == null:
		return _error("forge_hud not found")
	var pre_cat = _find_descendant_script(hud, "forge_crafting_catalog.gd")
	_forge_craft_opened = false
	if pre_cat == null:
		_forge_craft_opened = true
		if hud.has_method("open"):
			hud.call("open")
		else:
			return _error("forge_hud has no open()")
	_forge_craft_recipe = recipe
	_forge_craft_retries = 0
	_forge_craft_step = 1
	_forge_craft_at = Time.get_ticks_msec() + 300
	_log("forge craft %s queued (opened=%s)" % [recipe, str(_forge_craft_opened)])
	return _reply({"queued": true, "recipe": recipe})


func _find_descendant_script(node: Node, suffix: String) -> Node:
	if node == null:
		return null
	for c in node.get_children():
		var scr = c.get_script()
		if scr != null and str(scr.resource_path).ends_with(suffix):
			return c
		var deeper = _find_descendant_script(c, suffix)
		if deeper != null:
			return deeper
	return null


func _forge_craft_tick() -> void:
	if _forge_craft_step == 0:
		return
	var now := Time.get_ticks_msec()
	if now < _forge_craft_at:
		return
	var hud = _find_by_script("forge_hud.gd")
	var cat: Node = null
	if hud != null:
		cat = _find_descendant_script(hud, "forge_crafting_catalog.gd")
	if _forge_craft_step == 1:
		if cat == null:
			_forge_craft_retries += 1
			if _forge_craft_retries <= 14:
				_forge_craft_at = now + 250
				return
			_log("forge craft failed: catalog not appeared")
			_forge_craft_step = 4
			_forge_craft_at = now + 100
			return
		if cat.has_method("ensure_built"):
			cat.call("ensure_built")
		if cat.has_method("_choose"):
			cat.call("_choose", _forge_craft_recipe)
		_forge_craft_step = 3
		_forge_craft_at = now + 450
		return
	if _forge_craft_step == 3:
		if cat != null and cat.has_method("_perform"):
			cat.call("_perform")
			_log("forge craft %s performed" % _forge_craft_recipe)
		else:
			_log("forge craft failed: catalog lost before perform")
		_forge_craft_step = 4
		_forge_craft_at = now + 1600
		return
	if _forge_craft_step == 4:
		if _forge_craft_opened and hud != null and hud.has_method("close"):
			hud.call("close")
		_forge_craft_step = 0
		_forge_craft_opened = false
		_forge_craft_recipe = ""


# Call a method on one of the game's own service scripts.  The forge
# services take the live state as their first argument, so it is prepended
# automatically unless the caller says otherwise.
func _call_service(path: String, req: Dictionary, with_state: bool = true) -> Dictionary:
	if not _state_ready():
		return _error("character not loaded")
	var scr = load(path)
	if scr == null:
		return _error("cannot load %s" % path)
	var obj = scr.new()
	var method := str(req.get("method", ""))
	if method == "" or not obj.has_method(method):
		return _error("no such method: %s" % method)
	var args = req.get("args", [])
	if typeof(args) != TYPE_ARRAY:
		return _error("args must be an array")
	var call_args: Array = []
	if with_state:
		call_args.append(_hero)
	for a in args:
		call_args.append(a)
	var res = obj.callv(method, call_args)
	return _reply({"result": res})


# --------------------------------------------------------------- museum

var _museum_orders: Array = []
var _museum_done: Dictionary = {}
var _museum_pending_at: Dictionary = {}
var _upgrade_jobs: Array = []
var _upgrade_last := 0


func _load_museum_orders() -> Array:
	if not _museum_orders.is_empty():
		return _museum_orders
	var f := FileAccess.open("res://data/museum-orders.json", FileAccess.READ)
	if f == null:
		return []
	var txt := f.get_as_text()
	f.close()
	var parsed = JSON.parse_string(txt)
	if typeof(parsed) == TYPE_DICTIONARY:
		_museum_orders = (parsed as Dictionary).get("orders", [])
	return _museum_orders


# Find every exhibit whose requirements we can already satisfy.
# 博物馆需要保留的物品 id。只保护两类，不能按「所有未完成订单的模板」来：
# 1108 个订单共需 4871 件装备，而玩家通常只有一百来件，全保护等于禁止分解。
#   1. 已开始（有部分进度）但未完成的订单 —— 它剩下的那几件别拆了
#   2. 当前就能捐的（feasible）—— auto_museum 下一轮会捐，别让分解抢先
var _museum_keep_cache: Dictionary = {}
var _museum_keep_at := 0

func _museum_keep_ids() -> Dictionary:
	var now := Time.get_ticks_msec()
	if now - _museum_keep_at < 60000:
		return _museum_keep_cache
	var keep := {}
	var ctx = _hero.call("museum_candidate_context")
	if typeof(ctx) == TYPE_DICTIONARY:
		var progress = (ctx as Dictionary).get("progress", {})
		if typeof(progress) == TYPE_DICTIONARY:
			for o in _load_museum_orders():
				var od = o as Dictionary
				var oid := str(od.get("id", ""))
				if oid == "" or not (progress as Dictionary).has(oid):
					continue
				var po = (progress as Dictionary)[oid]
				if typeof(po) != TYPE_DICTIONARY:
					continue
				var reqs = od.get("requirements", [])
				if typeof(reqs) != TYPE_ARRAY:
					continue
				for rq in (reqs as Array):
					var rqd = rq as Dictionary
					var rid := str(rqd.get("id", ""))
					if float((po as Dictionary).get(rid, 0.0)) >= 1.0:
						continue
					var cs = _hero.call("museum_candidates", oid, rid, ctx)
					if typeof(cs) == TYPE_ARRAY:
						for c in (cs as Array):
							keep[str((c as Dictionary).get("id", ""))] = true
	var scan := _museum_scan()
	if typeof(scan) == TYPE_DICTIONARY:
		for f in (scan.get("feasible", []) as Array):
			for iid in ((f as Dictionary).get("items", []) as Array):
				keep[str(iid)] = true
	_museum_keep_cache = keep
	_museum_keep_at = now
	return keep


func _museum_scan() -> Dictionary:
	if not _state_ready():
		return _error("character not loaded")
	var ctx = _hero.call("museum_candidate_context")
	if typeof(ctx) != TYPE_DICTIONARY:
		return _error("no museum context")
	var ctxd := ctx as Dictionary
	var progress = ctxd.get("progress", {})
	var by_template = ctxd.get("by_template", {})
	var orders := _load_museum_orders()
	var feasible: Array = []
	var blocked_upgrade := 0
	var done_count := 0
	for o in orders:
		var od = o as Dictionary
		var oid := str(od.get("id", ""))
		if oid == "" or _museum_done.has(oid):
			continue
		var reqs = od.get("requirements", [])
		if typeof(reqs) != TYPE_ARRAY or (reqs as Array).is_empty():
			continue

		# 服务端返回的该订单进度：{req_id: 0 或 1}
		var prog: Dictionary = {}
		if typeof(progress) == TYPE_DICTIONARY and (progress as Dictionary).has(oid):
			var po = (progress as Dictionary)[oid]
			if typeof(po) == TYPE_DICTIONARY:
				prog = po as Dictionary

		# 每一件需求独立判断：有候选就捐，不要求整个订单凑齐。
		# 游戏本身支持部分捐赠（progress 是 {r0:1, r1:0} 这种按需求记的），
		# 之前「必须全满足才算可行」会把差一件的订单全卡住。
		var picks: Array = []
		var all_done := true
		for rq in reqs:
			var rqd = rq as Dictionary
			var rid := str(rqd.get("id", ""))
			if float(prog.get(rid, 0.0)) >= 1.0:
				continue              # 这个需求已经捐过了
			all_done = false
			var tpl := str(rqd.get("template", ""))
			if typeof(by_template) == TYPE_DICTIONARY and not (by_template as Dictionary).has(tpl):
				if int(rqd.get("min_upgrade", 0)) > 0:
					blocked_upgrade += 1
				continue
			var cs = _hero.call("museum_candidates", oid, rid, ctx)
			if typeof(cs) != TYPE_ARRAY or (cs as Array).is_empty():
				if int(rqd.get("min_upgrade", 0)) > 0:
					blocked_upgrade += 1
				continue
			# 优先用服务器已登记（registered=true）的候选；没有时仍尝试本地
			# 掉落（2026-12-22 实测新掉落的本地装备可正常捐赠，只有部分旧
			# 物品回执服务器不认 item_not_owned；由助手按 progress 确认/冷却）
			var chosen := ""
			var fallback := ""
			for cand in (cs as Array):
				if typeof(cand) != TYPE_DICTIONARY:
					continue
				var cd = cand as Dictionary
				var cid := str(cd.get("id", ""))
				if cid == "":
					continue
				if bool(cd.get("registered", false)):
					chosen = cid
					break
				if fallback == "":
					fallback = cid
			if chosen == "":
				chosen = fallback
			if chosen == "":
				if int(rqd.get("min_upgrade", 0)) > 0:
					blocked_upgrade += 1
				continue
			picks.append(chosen)
		if all_done:
			done_count += 1
			continue
		if not picks.is_empty():
			var oname := str(od.get("name", ""))
			feasible.append({
				"id": oid,
				"name": oname,
				"name_cn": _cn(oname),
				"tier": str(od.get("tier", "")),
				"items": picks,
				"reward": od.get("reward", {}),
			})
	return _reply({
		"feasible": feasible,
		"total": orders.size(),
		"done": done_count,
		"blocked_by_upgrade": blocked_upgrade,
	})


# Donate the items for one exhibit (or every feasible one) so it lights up.
func _museum_light(req: Dictionary) -> Dictionary:
	if not _state_ready():
		return _error("character not loaded")
	var ctx = _hero.call("museum_candidate_context")
	if typeof(ctx) != TYPE_DICTIONARY:
		return _error("no museum context")
	var order_id := str(req.get("order_id", ""))
	var light_all := bool(req.get("all", false))
	var done: Array = []
	var pending: Array = []
	var errors: Array = []
	var targets: Array = []
	if order_id != "":
		targets.append(order_id)
	else:
		var scan = _museum_scan()
		for item in scan.get("feasible", []):
			targets.append(str((item as Dictionary).get("id", "")))
	for oid in targets:
		var scan = _museum_scan()
		var picks: Array = []
		for item in scan.get("feasible", []):
			if str((item as Dictionary).get("id", "")) == oid:
				picks = (item as Dictionary).get("items", [])
				break
		if picks.is_empty():
			errors.append({"order": oid, "error": "no candidates"})
			continue
		var plan = _hero.call("museum_donation_plan", oid, picks, ctx)
		var res = _hero.call("donate_to_museum_many", oid, picks)
		# 1.0.4 战斗中点亮返回 status=battle（被拒绝），离线/其它失败同理：
		# 只有真正提交/成功的才标记完成，否则下一轮扫描还要能重试
		var done_ok := true
		var status_text := ""
		if typeof(res) == TYPE_DICTIONARY:
			var rd = res as Dictionary
			status_text = str(rd.get("status", ""))
			if status_text in ["battle", "offline", "error", "failed", "invalid",
					"rejected", "inventory_stale", "unavailable", "busy",
					"no_candidates", "locked", "pending"]:
				done_ok = false
		elif typeof(res) == TYPE_BOOL and not bool(res):
			done_ok = false
		if done_ok:
			_museum_done[oid] = true
			done.append({"order": oid, "items": picks, "result": res})
			_log("museum light %s -> %s" % [oid, str(res).substr(0, 120)])
		elif status_text == "pending":
			_museum_pending_at[oid] = Time.get_ticks_msec() + 60000
			pending.append({"order": oid, "items": picks, "result": res})
			_log("museum light %s pending -> %s" % [oid, str(res).substr(0, 160)])
		else:
			errors.append({"order": oid, "error": status_text if status_text != "" else str(res).substr(0, 80)})
			_log("museum light %s rejected -> %s" % [oid, str(res).substr(0, 120)])
		if not light_all:
			break
	return _reply({"lit": done, "pending": pending, "errors": errors})


# Turn the game's own auto-repeat / auto-advance (push stages) on or off.
func _set_auto(req: Dictionary) -> Dictionary:
	var flow = _flow()
	if flow == null:
		return _error("adventure_flow not found")
	var applied := {}
	# 游戏里 auto_repeat=true 会把 auto_advance 置回 false（两者互斥）。
	# 先设 repeat 再设 advance，保证同时传入时 advance 优先；只想要 repeat 时
	# 调用方传 auto_advance=false 即可保持 repeat=true。
	if req.has("auto_repeat") and flow.has_method("_set_auto_repeat"):
		flow.call("_set_auto_repeat", bool(req.get("auto_repeat")))
		applied["auto_repeat"] = bool(req.get("auto_repeat"))
	if req.has("auto_advance") and flow.has_method("_set_auto_advance"):
		flow.call("_set_auto_advance", bool(req.get("auto_advance")))
		applied["auto_advance"] = bool(req.get("auto_advance"))
	_log("auto %s" % str(applied))
	return _reply(applied)


# Current farming stage, the highest cleared one and the defeat setting.
func _stage_state() -> Dictionary:
	if not _state_ready():
		return _error("character not loaded")
	_bind_world()
	var current = _hero.call("map_focus_stage")
	var difficulty := int(_hero.get("difficulty"))
	var completed = _hero.call("completed_for_difficulty", difficulty)
	var highest := 0
	if typeof(completed) == TYPE_ARRAY:
		for v in completed:
			highest = maxi(highest, int(v))
	return _reply({
		"current": int(current),
		"highest_cleared": highest,
		"difficulty": difficulty,
		"repeat_on_defeat": _repeat_on_defeat(),
		"running": _is_running(),
		"active_level": _active_level(),
		"clears": _run_clears,
		"defeats": _run_defeats,
		"run_stage": _run_stage,
		"last_signal": _last_signal,
		"power": _total_power(),
	})


# Total character combat power (the same number the game shows).
func _total_power() -> float:
	var eq = _hero.get("equipment")
	if typeof(eq) != TYPE_DICTIONARY:
		return 0.0
	var inst := _instances()
	var ctx = _hero.call("combat_power_context")
	for slot in (eq as Dictionary).keys():
		var cmp := _compare(inst.get(str((eq as Dictionary)[slot]), null), str(slot), ctx)
		if not cmp.is_empty():
			return float(cmp.get("total", 0.0))
	return 0.0


# Watch the combat director so we know when a stage is cleared or the hero
# dies - that is what "idle farming" actually looks like.
func _bind_world() -> void:
	if _island == null:
		_island = _find_by_script("island.gd")
	var c = _find_by_script("combat_director.gd")
	if c == null:
		return
	if c == _combat:
		return           # already bound to this instance
	# the world scene is reloaded on every stage change, so the old combat
	# director is gone and we have to bind the new one
	_combat = c
	if c.has_signal("level_completed"):
		c.connect("level_completed", Callable(self, "_on_level_completed"))
	if c.has_signal("hero_defeated"):
		c.connect("hero_defeated", Callable(self, "_on_hero_defeated"))
	_log("combat director bound (%s)" % str(c.get_path()))


func _on_level_completed() -> void:
	_run_clears += 1
	_run_active = false
	_last_signal = "level_completed"
	_log("stage cleared (clears=%d)" % _run_clears)


func _on_hero_defeated() -> void:
	_run_defeats += 1
	_run_active = false
	_last_signal = "hero_defeated"
	_log("hero defeated (defeats=%d)" % _run_defeats)


func _active_level() -> int:
	# the world scene is reloaded when a stage starts, so always look it up fresh
	var island = _find_by_script("island.gd")
	if island == null:
		return 0
	return int(island.get("active_level"))


# Actually start farming a stage: the map UI is the game's own entry point.
func _start_stage(req: Dictionary) -> Dictionary:
	if not _state_ready():
		return _error("character not loaded")
	_bind_world()
	var stage = req.get("stage", -1)
	if typeof(stage) == TYPE_FLOAT:
		stage = int(stage)
	if typeof(stage) != TYPE_INT or stage < 1:
		return _error("stage must be a positive int")
	if not bool(_hero.call("can_enter_stage", stage)):
		return _error("stage %d is locked" % stage)
	# 1.1.6 中 adventure_flow.explore() 对未通关的下一关会静默忽略（连网络请求
	# 都不发）；而 _travel() 是游戏自己切图/开车用的内部方法，带 60 秒加载超时
	# 时对已通关/未通关关卡、以及关卡进行中切换都有效。统一走 _travel()。
	var flow = _flow()
	if flow != null and flow.has_method("_travel"):
		flow.call("_travel", stage, "", 60000, 0)
		_run_stage = stage
		_run_active = true
		_run_seen = true
		_last_signal = "travel:%d" % stage
		_log("stage %d travel() requested" % stage)
		_pending_stage = stage
		_pending_step = 10
		_pending_at = Time.get_ticks_msec()
		return _reply({"stage": stage, "via": "travel"})
	# 老版本兜底：退回 explore()
	if _explore(stage):
		_run_stage = stage
		_run_active = true
		_run_seen = true
		_last_signal = "explore:%d" % stage
		_log("stage %d explore() requested" % stage)
		_pending_stage = stage
		_pending_step = 10
		_pending_at = Time.get_ticks_msec()
		return _reply({"stage": stage, "via": "explore"})
	return _error("adventure_flow._travel not available")


func _try_start_pending() -> void:
	if _pending_stage <= 0 and _pending_mode != "boss":
		return
	# the map and the level popup need a moment to lay themselves out
	var now := Time.get_ticks_msec()
	var delay := 400
	if _pending_step == 10:
		# 探索请求在服务端遇到 503 时游戏自己会重试约 30 秒（4 次），
		# 12 秒就判失败回退地图会再发一条 auto-repeat/explore，和原请求
		# 叠成 409 revision_conflict + 队列拥塞；这里等到 40 秒再回退。
		delay = 40000
	if _pending_mode == "boss":
		delay = 900
	if now - _pending_at < delay:
		return
	_pending_at = now
	if _pending_mode == "boss":
		_try_start_boss()
		return
	var map = _find_by_script("adventure_map.gd")
	if map == null:
		return
	if _pending_step == 10:
		# did _travel() actually start the stage? 1.1.6 没有 level_popup.gd，
		# 旧的回退到地图逻辑会卡在打开的地图上；这里只记录，由助手稍后重试。
		if _active_level() == _pending_stage:
			_log("stage %d running via travel()" % _pending_stage)
		else:
			_log("stage %d did not start via travel()" % _pending_stage)
		_pending_step = 0
		_pending_stage = 0
		return
	if _pending_step == 0:
		if not bool(map.get("is_open")):
			map.call("open")
		_pending_step = 1
		return
	if _pending_step == 1:
		# the level popup is created lazily by the map, so it may not exist
		# yet - open the map and try again on the next tick
		var popup = _find_by_script("level_popup.gd")
		if popup == null:
			if not bool(map.get("is_open")):
				map.call("open")
			return
		var markers = map.get("nodes")
		var marker = null
		if typeof(markers) == TYPE_ARRAY:
			for n in markers:
				if abs(float(n.get("id", 0)) - float(_pending_stage)) < 0.01:
					marker = n
					break
		if marker == null:
			_log("no marker for stage %d" % _pending_stage)
			_pending_stage = 0
			_pending_step = 0
			return
		popup.call("open", marker, {})
		_pending_step = 2
		return
	if _pending_step == 2:
		var popup = _find_by_script("level_popup.gd")
		if popup == null:
			return
		# a stage that was never cleared has to be "explored" first; a stage
		# that is already cleared can simply repeat
		var cleared := 0
		var completed = _hero.call("completed_for_difficulty", int(_hero.get("difficulty")))
		if typeof(completed) == TYPE_ARRAY:
			for v in completed:
				cleared = maxi(cleared, int(v))
		if _pending_stage <= cleared:
			popup.call("_request_auto_repeat")
			_run_active = true
			_run_seen = true
			_log("stage %d auto-repeat requested (active_level=%d)" % [_pending_stage, _active_level()])
		else:
			popup.call("_request_explore")
			_log("stage %d explore requested (active_level=%d)" % [_pending_stage, _active_level()])
		_pending_step = 0
		_pending_stage = 0

# The "welcome back" panel is created by the SaveManager autoload; press its
# own button so the world becomes interactive again.
func _dismiss_welcome() -> Dictionary:
	var save = get_tree().root.get_node_or_null("SaveManager")
	if save == null:
		return _reply({"pressed": []})
	var pressed: Array = []
	var queue: Array = [save]
	while queue.size() > 0:
		var n: Node = queue.pop_front()
		if n is Button:
			var b := n as Button
			if b.is_visible_in_tree() and not b.disabled:
				b.pressed.emit()
				pressed.append(b.text)
		for c in n.get_children():
			queue.push_back(c)
	if not pressed.is_empty():
		_log("dismissed welcome panel: %s" % str(pressed))
	return _reply({"pressed": pressed})


# List every visible button with its text (used to identify popups).
func _buttons() -> Dictionary:
	var out: Array = []
	var queue: Array = [get_tree().root]
	while queue.size() > 0:
		var n: Node = queue.pop_front()
		if n is Button:
			var b := n as Button
			out.append({
				"path": str(n.get_path()),
				"text": b.text,
				"visible": b.is_visible_in_tree(),
				"disabled": b.disabled,
			})
		for c in n.get_children():
			queue.push_back(c)
	return _reply({"buttons": out})


# Press one of the game's own buttons by text (no mouse involved).
func _press_button(req: Dictionary) -> Dictionary:
	var wanted = req.get("contains", [])
	if typeof(wanted) == TYPE_STRING:
		wanted = [wanted]
	if typeof(wanted) != TYPE_ARRAY or wanted.is_empty():
		return _error("contains must be a non-empty array of strings")
	var pressed: Array = []
	var queue: Array = [get_tree().root]
	while queue.size() > 0:
		var n: Node = queue.pop_front()
		if n is Button:
			var b := n as Button
			if b.is_visible_in_tree() and not b.disabled:
				var label := b.text.to_lower()
				for w in wanted:
					if label.find(str(w).to_lower()) >= 0:
						b.pressed.emit()
						pressed.append(b.text)
						break
		for c in n.get_children():
			queue.push_back(c)
	if not pressed.is_empty():
		_log("pressed: %s" % str(pressed))
	return _reply({"pressed": pressed})


# 关卡刷怪物种构成探测：group_spawn_schedule 的 profile/configure 返回 void，
# 只写成员变量，这里实例化后调用它再把内部字段读出来（供狩猎图鉴自动选关）。
func _spawn_profile(req: Dictionary) -> Dictionary:
	var scr = load("res://world/group_spawn_schedule.gd")
	if scr == null:
		return _error("cannot load group_spawn_schedule.gd")
	var obj = scr.new()
	var stage := int(req.get("stage", 1))
	var with_companion := bool(req.get("with_companion", true))
	var mode := str(req.get("mode", "profile"))
	var extra_groups := int(req.get("extra_groups", 0))
	if mode == "profile":
		if obj.has_method("profile"):
			obj.call("profile", stage, with_companion, extra_groups)
	elif obj.has_method("configure"):
		obj.call("configure", stage, req.get("waves", []), with_companion,
				extra_groups, int(req.get("simultaneous", 0)),
				req.get("pack_sizes", []))
	var out := {}
	for p in obj.get_property_list():
		var pn := str(p.get("name", ""))
		if pn == "" or pn == "script" or pn.begins_with("@"):
			continue
		if int(p.get("usage", 0)) & PROPERTY_USAGE_CATEGORY:
			continue
		var v = obj.get(pn)
		if typeof(v) == TYPE_DICTIONARY or typeof(v) == TYPE_ARRAY or typeof(v) == TYPE_STRING \
				or typeof(v) == TYPE_INT or typeof(v) == TYPE_FLOAT or typeof(v) == TYPE_BOOL:
			out[pn] = v
		else:
			out[pn] = str(v).substr(0, 300)
	return _reply({"stage": stage, "props": out})


# 导出某个物品模板在游戏里实际使用的缩略图（PNG base64），用于面板显示真实贴图。
func _icon_png(req: Dictionary) -> Dictionary:
	var tpl := str(req.get("template", ""))
	if tpl == "":
		return _error("template required")
	var node = _find_by_script("item_thumbnail.gd")
	if node == null:
		return _error("item_thumbnail not found")
	var tex = null
	for fn in ["_baked_tile", "_base_tile"]:
		if node.has_method(fn):
			var r = node.call(fn, tpl)
			if r != null and r is Texture2D:
				tex = r
				break
	if tex == null:
		return _error("no texture for %s" % tpl)
	var img: Image = tex.get_image()
	if img == null:
		return _error("no image")
	var buf := img.save_png_to_buffer()
	return _reply({"width": img.get_width(), "height": img.get_height(),
		"png_b64": Marshalls.raw_to_base64(buf)})


# 读取某个界面节点（如 item_thumbnail / TextureRect）当前显示的贴图并导出 PNG。
func _tex_png(req: Dictionary) -> Dictionary:
	var path := str(req.get("path", ""))
	if path == "":
		return _error("path required")
	var n = get_node_or_null(path)
	if n == null:
		return _error("no such node")
	var tex = null
	var v = n.get("texture")
	if v != null and v is Texture2D:
		tex = v
	if tex == null and n.has_method("_baked_tile"):
		var data = n.get("item_data")
		if typeof(data) == TYPE_DICTIONARY:
			var r = n.call("_baked_tile", str((data as Dictionary).get("template", "")))
			if r != null and r is Texture2D:
				tex = r
	if tex == null:
		return _error("no texture on node")
	var img: Image = tex.get_image()
	if img == null:
		return _error("no image")
	var buf := img.save_png_to_buffer()
	return _reply({"width": img.get_width(), "height": img.get_height(),
		"png_b64": Marshalls.raw_to_base64(buf)})


# Method list (with argument names) of any node's script.
func _script_methods(req: Dictionary) -> Dictionary:
	var script_path := str(req.get("script", ""))
	if script_path != "":
		var scr = load(script_path)
		if scr == null:
			return _error("cannot load %s" % script_path)
		var lines: Array = []
		for m in scr.get_script_method_list():
			var args: Array = []
			for a in m.get("args", []):
				args.append("%s:%s" % [str(a.get("name", "")), str(a.get("type", ""))])
			lines.append("%s(%s)" % [m.get("name", ""), ", ".join(args)])
		return _reply({"methods": lines})
	var path := str(req.get("path", ""))
	if path == "":
		return _error("path is required")
	var n := get_node_or_null(path)
	if n == null:
		return _error("no such node: %s" % path)
	var scr2 = n.get_script()
	if scr2 == null:
		return _error("node has no script")
	var lines2: Array = []
	for m in scr2.get_script_method_list():
		var args2: Array = []
		for a in m.get("args", []):
			args2.append("%s:%s" % [str(a.get("name", "")), str(a.get("type", ""))])
		lines2.append("%s(%s)" % [m.get("name", ""), ", ".join(args2)])
	return _reply({"methods": lines2})


# Call any method on any node (used to drive the game's own UI code).
func _call_node(req: Dictionary) -> Dictionary:
	var path := str(req.get("path", ""))
	var method := str(req.get("method", ""))
	if path == "" or method == "":
		return _error("path and method are required")
	var n := get_node_or_null(path)
	if n == null:
		return _error("no such node: %s" % path)
	if not n.has_method(method):
		return _error("no such method: %s" % method)
	var args = req.get("args", [])
	if typeof(args) != TYPE_ARRAY:
		return _error("args must be an array")
	var call_args: Array = []
	for a in args:
		call_args.append(a)
	var res = n.callv(method, call_args)
	return _reply({"result": res})


func _repeat_on_defeat() -> bool:
	var gs = get_tree().root.get_node_or_null("GameSettings")
	if gs == null:
		return false
	return bool(gs.get("repeat_cleared_stage_on_defeat"))


# Read or write the game's own "repeat the last cleared stage on defeat"
# setting, so the retreat behaviour can be guaranteed.
func _settings(req: Dictionary) -> Dictionary:
	var gs = get_tree().root.get_node_or_null("GameSettings")
	if gs == null:
		return _error("no GameSettings")
	var prop := "repeat_cleared_stage_on_defeat"
	if req.has("value"):
		gs.set(prop, bool(req.get("value")))
		_log("setting %s = %s" % [prop, str(bool(req.get("value")))])
	return _reply({"repeat_cleared_stage_on_defeat": gs.get(prop)})


# Move the character to another stage (the game's own bookkeeping call).
func _set_stage(req: Dictionary) -> Dictionary:
	if not _state_ready():
		return _error("character not loaded")
	var stage = req.get("stage", -1)
	if typeof(stage) == TYPE_FLOAT:
		stage = int(stage)
	if typeof(stage) != TYPE_INT or stage < 1:
		return _error("stage must be a positive int")
	if not bool(_hero.call("can_enter_stage", stage)):
		return _error("stage %d is locked" % stage)
	_hero.call("remember_map_stage", stage)
	_log("stage -> %d (now %s)" % [stage, str(_hero.call("map_focus_stage"))])
	return _reply({"stage": stage, "current": int(_hero.call("map_focus_stage"))})


# Ask the lobby to enter the world.  This fires the game's own button
# signal - no mouse, no synthetic input - so an external program can bring
# the character online unattended.
func _enter() -> Dictionary:
	var tree := get_tree()
	if tree == null or tree.root == null:
		return _error("no scene tree")
	var lobby = tree.root.get_node_or_null("CharacterLobby")
	if lobby == null:
		if _state_ready():
			return _reply({"entered": true, "note": "already in world"})
		return _error("CharacterLobby not found")
	var queue: Array = [lobby]
	while queue.size() > 0:
		var n: Node = queue.pop_front()
		if n is Button:
			var b := n as Button
			var t := b.text.to_lower()
			if t.contains("enter world") or t.contains("enter game"):
				if b.disabled:
					return _error("button '%s' is disabled" % b.text)
				_log("entering world via button '%s'" % b.text)
				b.pressed.emit()
				return _reply({"entered": true})
		for c in n.get_children():
			queue.push_back(c)
	return _error("Enter world button not found")
