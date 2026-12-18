-- 生成した GEO.lua を標準入力から読み、Mote の標準選択・後処理・復帰を順に通す。
local lib, dir, lang, case = arg[1], arg[2], arg[3], arg[4]
local spells = dofile(dir..'/spells.lua')
local skills = dofile(dir..'/skills.lua')
local abilities = dofile(dir..'/job_abilities.lua')
local buffs = dofile(dir..'/buffs.lua')
local ja = abilities[386]
assert(ja.en == 'Entrust' and ja.prefix == '/jobability' and ja.status == 584)
local buff = buffs[ja.status]
assert(buff.en == 'Entrust' and buff.ja == 'エントラスト')
-- refresh.lua は強化名を小文字にし、statics.lua の user_data_table は大小を区別せず引く。
local buff_mt = {__index=function(t, k)
    if type(k) == 'string' then return rawget(t, k:lower()) end
end}

-- Windower の初期化だけを外す。装備の選択には実際の Mote-Include を使う。
local file = assert(io.open(lib, 'rb'))
local mote, count = file:read('*a'):gsub('\ninit_include%(%)', '\n', 1)
file:close()
assert(count == 1, 'Mote-Include の初期化位置を確認してください')
local function noop() end
local worn, disabled, active = {}, {}, nil
local withheld = {}  -- GearSwap がロック解除まで保留する部位
local function combine(...)
    local result = {}
    for i=1,select('#', ...) do
        for k,v in pairs((select(i, ...))) do result[k] = v end
    end
    return result
end
local received_action, equip_count = nil, 0
local env = setmetatable({
    windower={raw_register_event=function(name, fn) assert(name == 'action') received_action = fn end},
    _global={}, _settings={}, mote_vars={set_breadcrumbs={append=noop, clear=noop}},
    sets={precast={JA={}, FC={}}, midcast={}},
    state={Buff={}, EquipStop={}, CombatForm={}, CombatWeapon={}, DefenseMode={current='None'},
           Kiting={}, CastingMode={current='Normal'}},
    classes={SpellMaps={}, CustomIdleGroups={}, CustomMeleeGroups={}, NoSkillSpells={contains=function() return false end}},
    player={name='Trial', main_job='GEO', status='Idle', hp=1, equipment=worn}, buffactive={}, pet={}, world={},
    areas={Cities={contains=function() return false end}},
    midaction=function() return active ~= nil, active end,
    pet_midaction=function() return false end, set_elemental_gear=noop, set_language=noop,
    empty={name="empty"}, set_combine=combine, add_to_chat=function(code, msg) assert(code ~= 123, msg) end,
    equip=function(...)
        equip_count = equip_count + 1
        for k,v in pairs(combine(...)) do
            if disabled[k] then withheld[k] = v elseif k ~= 'Pet' then worn[k] = v end
        end
    end,
}, {__index=_G})
env._G = env
local queued = {}
local cycling = case == 'wake' or case == 'emergency' or case == 'ordinary'
if cycling then env.send_command = function(cmd) queued[#queued+1] = cmd end end
for _, file in ipairs({'Modes.lua','Mote-SelfCommands.lua'}) do
    setfenv(assert(loadfile((lib:gsub('Mote%-Include%.lua$', file)))), env)()
end
for _, field in ipairs({'IdleMode','OffenseMode','HybridMode'}) do env.state[field] = env.M{} end
local system, sidecar = io.read('*a')
if arg[5] ~= 'combined' then
    system, sidecar = system:match('^(.-)\n%-%- GEO_gear%.lua\n(.*)$')
    assert(system and sidecar and (arg[5] ~= 'split') == (system:find('function init_gear_sets', 1, true) ~= nil))
end
-- ファイル検索だけを試験用にし、装備の上書き順は実物の load_sidecar に従う。
local utility = assert(io.open((lib:gsub('Mote%-Include%.lua$', 'Mote-Utility.lua')), 'rb'))
local loader = utility:read('*a'):match('function load_sidecar%(job%).-function optional_include%(filenames%).-\nend')
utility:close()
setfenv(assert(loadstring(assert(loader))), env)()
env.gearswap = {pathsearch=function(names) return sidecar and names[1] == 'GEO_gear.lua' end}
env.include = function(name)
    if name == 'GEO_gear.lua' then
        return setfenv(assert(loadstring(sidecar, '@GEO_gear.lua')), env)()
    end
    assert(name == 'Mote-Include.lua')
    setfenv(assert(loadstring(mote)), env)()
    env.load_sidecar(env.player.main_job)
    env.job_setup()
    env.user_setup()
    env.init_gear_sets()
end
setfenv(assert(loadstring(system, '@GEO.lua')), env)()
if arg[5] == 'bad_sleep' or arg[5] == 'bad_doom' then
    local path = arg[5] == 'bad_sleep' and 'sets.Sleep' or 'sets.midcast.IncreasedCursna'
    local ok, err = pcall(env.get_sets)
    assert(not ok and tostring(err):find(path, 1, true) and equip_count == 0, path..' の型エラーを明示')
    return
end
env.get_sets()
if case == 'layers' and arg[5] == 'sidecar' then
    assert(env.sets.idle.Pet.main == env.empty, '分割先の明示的な Pet を維持')
end

local function action(r, target)
    local kind = assert(({['/magic']='Magic', ['/jobability']='Ability'})[r.prefix])
    return {id=r.id, name=r[lang], english=r.en, japanese=r.ja, prefix=r.prefix, type=r.type,
            action_type=kind, skill=r.skill and skills[r.skill][lang], target={type=target, ispartymember=target == 'PLAYER'}}
end
local normal = lang == 'ja' and 'イドリス' or 'Idris'
local special = lang == 'ja' and 'ガーダ' or 'Gada'
local weapon = (case == 'partial' or case == 'unset') and normal or special
local neck = case == 'unset' and 'geo' or 'duration'
local function check(label, main, head, neckpiece)
    local got = table.concat({worn.main, worn.head, worn.neck}, '/')
    local want = table.concat({main, head, neckpiece}, '/')
    assert(got == want, lang..' '..case..' '..label..' 実際 '..got..' / 期待 '..want)
end
local function midcast(a)
    active = a  -- GearSwap の send_action は登録した spell をそのまま渡す
    env.midcast(a)
end
local function update_buff(id, gain)
    local name = buffs[id][lang]
    -- packet_parsing.lua は英語の sleep で詠唱登録を削除してから強化を更新し、通知する。
    if gain and name:lower() == 'sleep' then active = nil end
    env.buffactive[id] = gain and 1 or nil
    env.buffactive[name:lower()] = env.buffactive[id]
    return name
end
local function change(id, gain, other)
    -- 同じ更新で付いた強化は、最初の通知の時点でどちらも反映済み。
    local name = update_buff(id, gain)
    local second = other and update_buff(other, gain)
    env.buff_change(name, gain)
    if second then env.buff_change(second, gain) end
end
local function aftercast(a, interrupted)
    env._global.spell = active  -- flow.lua が command_registry から戻す元の詠唱
    active = nil  -- 結果・中断通知で midaction が解除されてから aftercast
    a.interrupted = interrupted
    env.aftercast(a)
    env._global.spell = nil
end
local function finish(a, interrupted)
    aftercast(a, interrupted)
    local status = env.player.status == 'Idle' and env.pet.isvalid and 'Luopan' or env.player.status
    check('復帰', status, status, status)
    assert(worn.body == status and worn.sub == status, '胴・サブの復帰')
end
local function cast(a, main, head, neckpiece, interrupted)
    env.precast(a)
    check('詠唱開始', 'FC', 'FC', 'FC')
    midcast(a)
    check(a.name..' midcast', main, head, neckpiece)
    finish(a, interrupted)
end

env.handle_equipping_gear('Idle')
if cycling then
    -- 遅延コマンドは送信せず、試験内で武器選択だけを Mote に通す。
    assert(table.remove(queued) == 'wait 3; gs c weapons')
    env.self_command({'weapons'})
    env.buffactive = setmetatable({}, buff_mt)
    assert(not env.sets.idle.main and not env.sets.engaged.main and not env.sets.precast.FC.main)
    assert(not env.sets.midcast[skills[44][lang]].main and env.sets.Sleep.main)
end
if case == 'wake' then
    assert(not env.sets.midcast.Entrust.main)
    for _, interrupted in ipairs({false,true}) do
        env.self_command({'cycle','MainWeapons'})
        assert(worn.main == env.state.MainWeapons.current)
        if interrupted then
            worn.main = special  -- 選択中の武器とは別の武器を手動で装備
            env.sets.midcast.Entrust.sub = env.empty
        end
        local weapon = worn.main
        change(buff.id,true)
        local a = action(spells[770], 'PLAYER')
        env.precast(a)
        midcast(a)
        assert(worn.main == weapon and worn.neck == 'Duration')
        if interrupted then worn.sub = 'Manual' end  -- 睡眠前の値より詠唱の明示指定を優先
        change(2,true)
        assert(worn.main == env.sets.Sleep.main and worn.main ~= weapon)
        if interrupted then change(15,true) end
        local count = equip_count
        change(2,false)
        assert(worn.main == weapon, '起床直後 '..worn.main..' / 期待 '..weapon)
        change(buff.id,false)
        if env.midaction() then
            assert(lang == 'ja' and equip_count == count + 1 and #queued == 0)
            assert(worn.neck == 'Duration' and worn.hands == (interrupted and 'Cursna' or 'Geo'))
            if interrupted then
                assert(worn.sub == env.empty)
                change(15,false)
            end
            aftercast(a, interrupted)
        else
            assert(lang == 'en' and #queued == 0, '起床後に武器を再選択しない')
        end
        assert(worn.main == weapon and worn.neck == 'Idle')
        local next_spell = action(spells[770], 'SELF')
        env.precast(next_spell)
        midcast(next_spell)
        assert(worn.main == weapon and worn.neck ~= 'Duration', '次の通常インデ')
        aftercast(next_spell)
        if lang == 'en' then break end
    end
    return
end
if case == 'emergency' or case == 'ordinary' then
    local entrusted = case == 'emergency'
    local doom, sleep = env.sets.midcast.IncreasedCursna, env.sets.Sleep
    local manual = lang == 'ja' and 'カジャロッド' or 'Kaja Rod'
    env.self_command({'cycle','MainWeapons'})
    assert(worn.main == normal and entrusted == (env.sets.midcast.Entrust ~= nil))
    local function start()
        worn.main = manual
        if entrusted then change(buff.id,true) end
        local a = action(spells[770], entrusted and 'PLAYER' or 'SELF')
        env.precast(a)
        midcast(a)
        assert(worn.main == manual and (worn.neck == 'Duration') == entrusted)
        return a
    end
    for _, status in ipairs({'Idle','Engaged'}) do
        env.player.status = status
        for _, interrupted in ipairs({false,true}) do
            local a = start()
            change(15,true)
            assert(worn.main == doom.main and worn.hands == 'Cursna')
            change(15,false)
            assert(worn.main == manual, '宣告解除直後 '..worn.main)
            if entrusted then
                assert(worn.hands == 'Geo' and worn.neck == 'Duration')
                change(buff.id,false)
            end
            aftercast(a,interrupted)
            assert(worn.main == manual and worn.neck == status)
            local next_spell = action(spells[770], 'SELF')
            env.precast(next_spell)
            midcast(next_spell)
            assert(worn.main == manual and worn.neck ~= 'Duration')
            aftercast(next_spell)
        end
        local other = {[2]=15,[15]=2}
        for _, first in ipairs({2,15,0}) do
            for _, lost in ipairs({2,15}) do
                local a = start()
                if first == 0 then change(15,true,2) else change(first,true) change(other[first],true) end
                assert(worn.main == sleep.main)
                if env.midaction() then aftercast(a,true) end
                change(lost,false)
                assert(worn.main == (lost == 2 and doom.main or sleep.main))
                change(other[lost],false)
                assert(worn.main == manual and worn.hands == status and #queued == 0, '重複解除 '..worn.main)
                if entrusted then change(buff.id,false) end
            end
        end
    end
    -- 本体で被カーズナの自動検知も有効な場合。宣告解除と被魔法の終了は別の通知。
    if arg[5] == 'combined' then
        assert(received_action and spells[20].en == 'Cursna')
        env.windower.ffxi = {get_player=function() return {id=1} end, get_mob_by_id=function() return {in_party=true} end}
        env.coroutine = {schedule=function(fn, delay) assert(type(fn)=='function' and delay > 0) end}
        for _, first in ipairs({true, false}) do
            change(15,true)
            received_action({category=8,actor_id=2,param=24931,targets={{id=1,actions={{param=20}}}}})
            assert(table.remove(queued) == 'gs c received_save; gs equip sets.midcast.IncreasedCursna')
            env.self_command({'received_save'})
            env.equip(doom)
            if first then change(15,false) end
            received_action({category=4,actor_id=2,param=20})
            assert(table.remove(queued) == 'gs c received_restore')
            env.self_command({'received_restore'})
            if not first then change(15,false) end
            assert(worn.main == manual, '被カーズナ終了後 '..worn.main)
        end
    end
    -- 緊急中の武器選択と、その後の手動変更。
    change(15,true)
    env.self_command({'cycle','MainWeapons'})
    assert(worn.main == doom.main)
    change(15,false)
    assert(worn.main == env.state.MainWeapons.current)
    change(2,true)
    worn.main = manual
    change(2,false)
    assert(worn.main == manual and #queued == 0)
    if entrusted and arg[5] == 'sidecar' then
        -- 切り替え欄を使い始める前の専用武器が分割先に残っている場合。
        env.sets.midcast.Entrust.main = special
        change(buff.id,true)
        local a = action(spells[770], 'PLAYER')
        env.precast(a)
        midcast(a)
        assert(worn.main == special)
        change(15,true)
        env.self_command({'cycle','MainWeapons'})
        aftercast(a,true)
        assert(worn.main == doom.main)
        change(15,false)
        assert(worn.main == env.state.MainWeapons.current, '詠唱中に選び直した武器 '..worn.main)
        change(buff.id,false)
        worn.main = manual
    end
    -- 部位別に解除。空の遠隔は GearSwap の empty で外す。
    worn.sub, worn.range = 'Shield', 'empty'
    doom.sub, sleep.range = env.empty, {name='SlipRange'}
    change(15,true)
    change(2,true)
    change(15,false)
    assert(worn.main == sleep.main and worn.sub == 'Shield' and worn.range == sleep.range)
    change(2,false)
    assert(worn.main == manual and worn.range == env.empty)
    disabled.main = true
    change(15,true)
    assert(worn.main == manual and withheld.main == doom.main)
    change(15,false)
    assert(worn.main == manual and withheld.main == manual, 'ロック解除時に被カーズナ武器を残さない')
    disabled.main = nil
    env.equip(withheld)
    assert(worn.main == manual)
    local warnings = {}
    env.add_to_chat = function(code, msg)
        assert(code == 123 and msg:find('main',1,true))
        warnings[#warnings+1] = msg
    end
    worn.main = nil
    change(15,true)
    assert(#warnings == 1 and worn.hands == 'Cursna')
    change(15,false)
    assert(worn.main == doom.main, '未取得の武器を空きや選択中の武器で代用しない')
    worn.main = manual
    change(15,true)
    worn.main = nil
    change(15,false)
    assert(#warnings == 2 and worn.main == nil)
    return
end
if arg[5] == 'inactive' then
    local count = equip_count
    for _, id in ipairs({2,15}) do
        change(id,true)
        change(id,false)
    end
    assert(equip_count == count, '緊急装備が空または未設定なら着替えない')
    change(buff.id,true)
    change(15,true)
    local a = action(spells[770], 'SELF')
    env.precast(a)
    midcast(a)
    assert(worn.main == special and worn.hands == 'geo')
    count = equip_count
    change(15,false)
    assert(equip_count == count)
    aftercast(a)
    return
end
if case == 'modes' then
    local idle, engaged = env.sets.idle, env.sets.engaged
    local function start()
        local a = action(spells[770], 'PLAYER')
        env.precast(a)
        midcast(a)
        return a
    end
    env.buffactive = setmetatable({}, buff_mt)
    for _, entry in ipairs({{'Idle','IdleMode','DT',idle.DT,idle.main},
                            {'Engaged','OffenseMode','Acc',engaged.Acc,engaged.main},
                            {'Engaged','HybridMode','DT',engaged.DT,engaged.main}}) do
        local status, field, option, selected, weapon = unpack(entry)
        env.player.status = status
        local function cycle(expected)
            env.self_command({'cycle', field})
            assert(env.state[field].current == expected, field..' の切り替え')
        end
        for _, interrupted in ipairs({false,true}) do
            selected.main = interrupted and env.empty or 'ModeWeapon'
            change(buff.id,true)
            local spell = start()
            if interrupted then change(15,true) end
            local count = equip_count
            cycle(option)
            assert(worn.main == special and worn.hands == (interrupted and 'Cursna' or 'geo') and worn.head == 'single',
                   field..' 詠唱中 '..tostring(worn.main))
            assert(equip_count == count, 'モードだけを変更')
            aftercast(spell, interrupted)
            assert(equip_count == count + 1 and worn.main == selected.main and worn.body == selected.body)
            if interrupted then change(15,false) end
            cycle('Normal')
            assert(worn.main == weapon, '詠唱後の切り替え')
        end
        change(buff.id,false)
        local normal_cast = start()
        cycle(option)
        assert(worn.main == env.empty, '通常インデの切り替えは即時')
        aftercast(normal_cast)
        selected.main = nil
        for _, interrupted in ipairs({false,true}) do
            change(buff.id,true)
            start()
            assert(worn.main == special and worn.head == 'single' and worn.hands == 'geo')
            change(buff.id,false)
            aftercast(action(spells[770], 'PLAYER'), interrupted)
            assert(worn.main == weapon, field..' 復帰 '..worn.main)
            assert(worn.body == selected.body and worn.hands == 'geo', '通常防具で補わない')
            local next_spell = start()
            assert(worn.main == weapon and worn.head == 'single', '次の通常インデに専用武器を残さない')
            aftercast(next_spell)
        end
        change(buff.id,true)
        for _, value in ipairs({'Explicit',env.empty}) do
            selected.main = value
            aftercast(start(),true)
            assert(worn.main == value)
        end
        selected.main, disabled.main, worn.main = nil, true, 'Locked'
        aftercast(start())
        assert(worn.main == 'Locked')
        disabled.main = nil
        -- 英語の sleep では aftercast が届かない。復帰先を直接指定した場合も確認。
        if lang == 'en' then selected.main = weapon end
        for _, with_weapon in ipairs({false,true}) do
            env.sets.Sleep.main = with_weapon and 'SleepWeapon' or nil
            local interrupted = start()
            change(2,true)
            assert(env.midaction() == (lang == 'ja'))
            if env.midaction() then aftercast(interrupted,true) end
            assert(worn.head == 'Sleep')
            change(2,false)
            assert(worn.main == weapon, field..' 起床直後 '..worn.main)
        end
        selected.main = nil
        worn.main = 'Other'
        change(2,true)
        change(2,false)
        assert(worn.main == 'Other', '詠唱していなければ睡眠前の武器を維持')
        env.sets.Sleep.main = nil
        cycle('Normal')
    end
    env.player.status = 'Idle'
    local spell = start()
    change(15,true)
    assert(worn.hands == 'Cursna')
    change(15,false)
    assert(worn.hands == 'geo' and worn.head == 'single' and worn.main == special)
    change(2,true)
    change(2,false)
    if env.midaction() then
        assert(worn.head == 'single' and worn.hands == 'geo' and worn.main == special)
        aftercast(spell,true)
    end
    assert(worn.head == 'Idle' and worn.main == idle.main)
    spell = start()
    change(15,true)
    aftercast(spell)
    assert(worn.hands == 'Cursna')
    change(15,false)
    assert(worn.hands == 'Idle' and worn.main == idle.main)
    -- 復帰先の判定は詠唱後に行い、専用にないサブは通常戦闘の値で補わない。
    env.self_command({'cycle','OffenseMode'})
    engaged.sub, worn.sub = 'BattleSub', 'OtherSub'
    spell = start()
    env.player.status = 'Engaged'
    env.status_change('Engaged', 'Idle')
    assert(worn.main == special)
    aftercast(spell)
    assert(worn.main == engaged.main and worn.body == engaged.Acc.body and worn.sub == 'OtherSub')
    return
end
if case == 'sequence' or case == 'control' or case == 'manual' or case == 'manual_unset' then
    local manual = case == 'manual' or case == 'manual_unset'
    local enabled = case == 'sequence' or case == 'manual'
    local idle, fc = env.sets.idle, env.sets.precast.FC
    local indi = spells[770]
    assert(indi.en == 'Indi-Refresh' and buffs[15].en == 'doom' and buffs[15].ja == '死の宣告')
    assert((received_action == nil) == (arg[5] == 'late'), '被強化の自動検知は本体の登録に従う')
    assert(not env.sets.midcast[indi.ja] and not env.sets.precast.JA[ja.ja])
    env.buffactive = setmetatable({}, buff_mt)
    for _, target in ipairs({'SELF','PLAYER'}) do
        local ability = action(ja, 'SELF')
        env.precast(ability)
        midcast(ability)
        assert(worn.main == (manual and 'JA' or idle.main), '発動用 '..tostring(worn.main))
        aftercast(ability)
        change(buff.id, true)
        local stone = action(spells[159], 'MONSTER')
        env.precast(stone)
        midcast(stone)
        assert(worn.main == env.sets.midcast[stone.skill].main)
        aftercast(stone)
        local spell = action(indi, target)
        env.precast(spell)
        assert(worn.main == fc.main)
        midcast(spell)
        assert(worn.head == (manual and 'single' or 'geo'), '魔法個別 '..worn.head)
        assert(worn.main == (enabled and special or (manual and fc.main or normal)))
        change(buff.id, false)
        aftercast(action(indi, target))
        assert(worn.main == idle.main)
    end
    if manual then
        -- 分割先に明示した日本語名と英名はどちらも残す。
        env.sets.precast.JA[ja.ja] = {main='指定'}
        env.sets.midcast[indi.ja] = {head='指定'}
        env.precast(action(ja, 'SELF'))
        assert(worn.main == (lang == 'ja' and '指定' or 'JA'))
        local spell = action(indi, 'SELF')
        env.precast(spell)
        midcast(spell)
        assert(worn.head == (lang == 'ja' and '指定' or 'single'))
        assert(env.sets.precast.JA[ja.en].main == 'JA' and env.sets.midcast[indi.en].head == 'single')
        aftercast(spell)
        if lang == 'ja' then
            env.sets.midcast[indi.ja] = nil
            local unknown = action(indi, 'SELF')
            unknown.english = nil
            env.precast(unknown)
            assert(env.sets.midcast[indi.ja] == nil, '英名を取得できない場合は別名を作らない')
            env.sets.midcast[indi.en] = false
            local ok, err = pcall(env.precast, action(indi, 'SELF'))
            assert(not ok and tostring(err):find(indi.en, 1, true), '破損した英名セットの診断')
        end
        return
    end
    for _, status in ipairs({'Idle', 'Engaged'}) do
        env.player.status = status
        local back = status == 'Idle' and idle.main or 'Engaged'
        change(buff.id, true)
        change(15, true)
        assert(worn.hands == 'Cursna', '死の宣告の付与直後の手 '..tostring(worn.hands))
        local spell = action(indi, 'PLAYER')
        env.precast(spell)
        midcast(spell)
        if enabled then assert(worn.hands == 'Cursna', '宣告中の詠唱開始 '..worn.hands) end
        change(15, false)
        assert(worn.main == (enabled and special or back), '死の宣告解除 '..worn.main)
        assert(worn.hands == (enabled and 'geo' or status), '宣告解除直後の手 '..worn.hands)
        if enabled and status == 'Engaged' then
            env.sets.midcast.IncreasedCursna.main = 'DoomWeapon'
            env.sets.Sleep.main = 'SleepWeapon'
        end
        change(15, true)
        assert(worn.hands == 'Cursna', '詠唱中も被カーズナを適用')
        if enabled then assert(worn.main == (env.sets.midcast.IncreasedCursna.main or special)) end
        change(15, false)
        assert(worn.main == (enabled and special or back), '詠唱中の被カーズナ解除 '..worn.main)
        assert(worn.hands == (enabled and 'geo' or status), '途中付与・解除直後の手 '..worn.hands)
        change(2, true)
        assert(env.midaction() == (lang == 'ja'))
        assert(worn.head == 'Sleep', '詠唱中も睡眠装備を適用')
        if enabled and status == 'Engaged' then
            assert(worn.main == 'SleepWeapon')
            change(15, true)
            change(15, false)
            assert(worn.main == 'SleepWeapon', '睡眠が続く間は睡眠装備を維持')
        end
        change(2, false)
        local ongoing = enabled and env.midaction()
        assert(worn.main == (ongoing and special or back), '睡眠解除 '..worn.main)
        assert(worn.head == (ongoing and 'geo' or status), '睡眠解除直後の頭 '..worn.head)
        if env.midaction() then aftercast(action(indi, 'PLAYER'), status == 'Engaged') end
        assert(worn.main == back and worn.hands == status)
    end
    if enabled then
        for _, id in ipairs({770, 809}) do
            change(buff.id, id == 809)
            local spell = action(spells[id], 'SELF')
            env.precast(spell)
            midcast(spell)
            change(15, true)
            change(15, false)
            assert(worn.main == 'Engaged', '通常インデとジオは従来どおり解除時に復帰')
            aftercast(spell)
        end
        env.player.status, env.pet.isvalid = 'Idle', true
        local gear, petset = env.sets.midcast.Entrust, idle.Pet
        local function ammo_trial(interrupted, expected)
            local spell = action(indi, 'SELF')
            env.precast(spell)
            midcast(spell)
            if not disabled.ammo and gear.ammo then assert(worn.ammo == gear.ammo) end
            aftercast(action(indi, 'SELF'), interrupted)
            assert(worn.body == 'Luopan' and worn.ammo == expected, '羅盤待機の矢弾 '..tostring(worn.ammo))
        end
        assert(gear.ammo and idle.ammo and gear.ammo ~= idle.ammo)
        ammo_trial(false, idle.ammo)
        ammo_trial(true, idle.ammo)
        petset.ammo = 'Explicit'
        ammo_trial(false, 'Explicit')
        petset.ammo = env.empty
        ammo_trial(true, env.empty)
        petset.ammo, disabled.ammo, worn.ammo = nil, true, 'Locked'
        disabled.main, worn.main = true, 'Locked'
        ammo_trial(true, 'Locked')
        assert(worn.main == 'Locked')
        disabled.main = nil
        disabled.ammo, petset.range = nil, 'Other'
        ammo_trial(false, gear.ammo)  -- 羅盤用の別の遠隔には通常待機の矢弾を強制しない
        petset.range, petset.ranged = nil, 'Other'
        ammo_trial(false, gear.ammo)
        petset.ranged, gear.range = nil, 'Other'
        ammo_trial(false, gear.ammo)
        gear.range, gear.ammo, worn.ammo = nil, nil, 'Unchanged'
        ammo_trial(false, 'Unchanged')
    end
    return
end
if arg[5] == 'missing' or arg[5] == 'broken' then
    env.buffactive = {[buff.id]=1}
    local before = worn.main
    local ok, err = pcall(env.midcast, action(spells[770], 'SELF'))
    assert(not ok and tostring(err):find('sets.midcast.Entrust', 1, true), arg[5]..' 診断なし '..tostring(err))
    assert(worn.main == before and worn.head == 'Idle' and worn.neck == 'Idle', '異常時に装備を変えない')
    return
end
local ability = action(ja, 'SELF')
local individual = case == 'custom' or case == 'layers' or case == 'unset' or case == 'legacy'
local activation = individual and 'JA' or 'Idle'
env.precast(ability)
check('アビ開始', activation, 'Idle', 'Idle')
midcast(ability)
check('アビ発動', activation, 'Idle', 'Idle')
finish(ability)

env.buffactive = {[buff.id]=1, [buff[lang]]=1}
cast(action(spells[159], 'MONSTER'), 'Stone', 'Stone', 'Stone')
worn.main = 'changed'
cast(action(spells[779], 'PLAYER'), weapon, 'geo', neck)
env.player.status = 'Engaged'
cast(action(spells[809], 'PLAYER'), normal, 'geo', 'geo')
cast(action(spells[771], 'SELF'), weapon, 'geo', neck, true)
env.buffactive = {[buff.id]=1}
cast(action(spells[779], 'PLAYER'), weapon, 'geo', neck)
env.buffactive = setmetatable({[buff[lang]:lower()]=1}, buff_mt)
local indi = action(spells[770], 'PLAYER')
local single_main = case == 'unset' and 'FC' or weapon
local single_neck = case == 'unset' and 'FC' or neck
cast(indi, single_main, individual and 'single' or 'geo', single_neck)
indi = action(spells[770], 'PLAYER')
indi.english, indi.target = nil, nil  -- 表示名だけでも判定でき、対象の情報に依存しない
cast(indi, single_main, individual and 'single' or 'geo', single_neck)
env.midcast({action_type='Item', type='Item', prefix='/item', name=spells[779][lang],
             english=spells[779].en, target={type='PLAYER'}})
check('同名のアイテム', 'Engaged', 'Engaged', 'Engaged')

local a = action(spells[779], 'SELF')
env.precast(a)
finish(a, true)  -- midcast 前に中断
a = action(spells[779], 'SELF')
env.precast(a)
env.buffactive = {}  -- 詠唱開始後に効果が切れる
midcast(a)
check('効果切れ', normal, 'geo', 'geo')
finish(a)
cast(action(spells[779], 'SELF'), normal, 'geo', 'geo')
if case == 'custom' then cast(action(spells[770], 'SELF'), 'single', 'single', 'single') end
if case == 'layers' or case == 'unset' or case == 'legacy' then
    -- 通常時の個別装備は従来どおり。頭以外は FC のまま。
    cast(action(spells[770], 'SELF'), 'FC', 'single', 'FC')
end

if case == 'layers' then
    env.buffactive = {[buff.id]=1}
    local spell = action(spells[770], 'SELF')
    env.precast(spell)
    assert(worn.body == 'FC' and worn.sub == 'FC')
    midcast(spell)
    check('共通→個別→専用', special, 'single', 'duration')
    assert(worn.body == 'geo' and worn.sub == 'geo', '一般装備の胴・サブが必要、実際 '..worn.body..'/'..worn.sub)
    finish(spell)

    -- export の未指定と異なり、Lua に明記した empty は GearSwap の同じテーブルで届く。
    local own = env.sets.midcast['Indi-Refresh']
    own.sub = env.empty
    env.sets.midcast.Entrust.hands = env.empty
    local body = {name='Augmented', augments={'Pet: Haste+1'}, priority=10}
    env.sets.midcast[skills[44][lang]].body = body
    disabled.main = true
    spell = action(spells[770], 'PLAYER')
    env.precast(spell)
    midcast(spell)
    check('メイン固定', 'Engaged', 'single', 'duration')
    assert(worn.sub == env.empty and worn.hands == env.empty and worn.body == body)
    disabled.main = nil
    finish(spell, true)

    -- 分割先で専用セットを空にした場合は通常の個別選択に戻す。
    env.sets.midcast.Entrust = {}
    spell = action(spells[770], 'SELF')
    env.precast(spell)
    midcast(spell)
    check('空の専用セット', 'FC', 'single', 'FC')
    assert(worn.sub == env.empty and worn.body == 'FC')
    env.player.status = 'Idle'
    env.status_change('Idle', 'Engaged')
    check('空の専用セットで戦闘終了', 'Idle', 'Idle', 'Idle')
    finish(spell)
end

local function status_change(new)
    local old = env.player.status
    env.player.status = new
    env.status_change(new, old)
end
local function luopan(gain)
    env.pet.isvalid = gain
    env.pet_change(env.pet, gain)
end
if case == 'luopan' then
    status_change('Idle')
    luopan(true)
    local idle, petset, dedicated = env.sets.idle, env.sets.idle.Pet, env.sets.midcast.Entrust
    assert(petset.body == 'Luopan' and petset.main == nil)
    local function trial(id, interrupted, expected, removed)
        local spell = action(spells[id], 'SELF')
        env.precast(spell)
        midcast(spell)
        local main = worn.main
        -- 通知の spell は元と別。効果は結果通知の前に消えてもよい。
        env.buffactive[buff.id] = nil
        -- 麻痺などで登録を先に消したときは、元の spell だけが aftercast に渡る。
        if removed then active = nil end
        aftercast(removed and spell or action(spells[id], 'SELF'), interrupted)
        assert(worn.main == expected, lang..' 羅盤復帰 '..tostring(interrupted)..' '..tostring(main)..' → '..tostring(worn.main)..' 期待 '..tostring(expected))
        assert(worn.body == 'Luopan')
    end
    for _, interrupted in ipairs({false, true}) do
        env.buffactive = {[buff.id]=1}
        trial(770, interrupted, 'Idle')
        assert(petset.main == nil and worn.sub == 'geo' and worn.head == 'geo', '専用で替えていない枠は補わない')
    end
    env.buffactive = {[buff.id]=1}
    trial(770, true, 'Idle', true)
    env.buffactive = {[buff.id]=1}
    trial(809, false, normal)
    trial(770, false, normal)
    dedicated.sub, dedicated.range = env.empty, 'Instrument'
    petset.main, petset.sub = 'PetWeapon', env.empty
    env.buffactive = {[buff.id]=1}
    trial(770, false, 'PetWeapon')
    assert(worn.sub == env.empty and worn.range == 'Idle')
    petset.main, petset.sub = env.empty, nil
    env.buffactive = {[buff.id]=1}
    trial(770, true, env.empty)
    assert(worn.sub == 'Idle')
    petset.main, disabled.main, worn.main = nil, true, 'Locked'
    env.buffactive = {[buff.id]=1}
    trial(770, true, 'Locked')
    disabled.main = nil
    env.buffactive = setmetatable({[buff.id]=1, [buffs[2][lang]]=1}, buff_mt)
    env.sets.Sleep.main = 'Emergency'
    trial(770, false, 'Emergency')
    assert(worn.head == 'Sleep')
    env.buffactive = {[buff.id]=1}
    idle.main = nil
    trial(770, false, special)  -- 復帰先が未指定なら、別の武器を推測しない
end
if case == 'basic' or case == 'partial' or case == 'unset' then
    status_change('Idle')
    luopan(true)
    check('詠唱前の羅盤', 'Luopan', 'Luopan', 'Luopan')
    env.buffactive = {[buff.id]=1}
    local spell = action(spells[779], 'PLAYER')
    env.precast(spell)
    midcast(spell)
    if case == 'partial' then
        status_change('Engaged')
        check('詠唱中に戦闘開始', normal, 'geo', neck)
        finish(spell, true)
        status_change('Idle')
    else
        luopan(false)
        if case == 'unset' then
            check('専用未設定なら通常の復帰', 'Idle', 'Idle', 'Idle')
        else
            check('詠唱中に羅盤消失', special, 'geo', neck)
            env.buffactive = {}
            env.buff_change(buff[lang], false)
            status_change('Engaged')
            check('midcast 後の効果消失と戦闘開始', special, 'geo', neck)
        end
        finish(action(spells[779], 'PLAYER'))  -- 成功通知の spell は詠唱時と別の表
    end
    status_change('Idle')
    luopan(true)
    check('完了・中断後の羅盤', 'Luopan', 'Luopan', 'Luopan')
    env.buffactive = {[buff.id]=1}
    for _, id in ipairs({159, 809}) do
        local other = action(spells[id], 'MONSTER')
        env.precast(other)
        midcast(other)
        status_change('Engaged')
        check('他の魔法の戦闘開始', 'Engaged', 'Engaged', 'Engaged')
        status_change('Idle')
        finish(other)
    end
    if case == 'basic' then
        spell = action(spells[770], 'SELF')
        env.precast(spell)
        midcast(spell)
        status_change('Engaged')
        status_change('Idle')
        check('自分宛も詠唱中だけ保護', special, 'geo', neck)
        finish(spell)
        spell = action(spells[770], 'SELF')
        env.precast(spell)
        midcast(spell)
        change(2, true)
        assert(worn.head == 'Sleep', '緊急装備を妨げない')
        if env.midaction() then aftercast(spell, true) end
        change(2, false)
        check('詠唱終了後に睡眠解除', 'Luopan', 'Luopan', 'Luopan')
    end
    luopan(false)
    status_change('Engaged')
    env.buffactive = {}
    spell = action(spells[779], 'SELF')
    env.precast(spell)
    midcast(spell)
    env.buffactive = {[buff.id]=1}
    luopan(true)
    check('midcast 後の効果付与は対象外', 'Engaged', 'Engaged', 'Engaged')
    finish(spell)
    luopan(false)
end

if case == 'basic' then
    -- アビを使った直後でなくても、効果中は実際の全インデ・ジオを区別する。
    env.buffactive = {[buff.id]=1}
    for _, r in pairs(spells) do
        if r.skill == 44 then
            assert(r.prefix == '/magic' and r.type == 'Geomancy')
            local indi_spell = r.en:sub(1, 5) == 'Indi-'
            assert(indi_spell == (r.ja:find('^インデ') ~= nil))
            cast(action(r, 'PLAYER'), indi_spell and special or normal, 'geo', indi_spell and neck or 'geo')
        end
    end

    -- 分割ファイルの不一致や魔法名の欠落は、専用装備を適用せず原因を示す。
    local function expect_error(spell, key)
        local ok, err = pcall(env.midcast, spell)
        assert(not ok and tostring(err):find(key, 1, true), '診断なし '..key..' '..tostring(err))
        check('異常時に装備を変えない', 'Engaged', 'Engaged', 'Engaged')
    end
    expect_error({action_type='Magic'}, 'spell.name')
    env.sets.midcast.Entrust = 'invalid'
    expect_error(a, 'sets.midcast.Entrust')
    env.sets.midcast.Entrust = nil
    expect_error(a, 'sets.midcast.Entrust')
end
