#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""apply_fixes.py — 落地 2026-12-12 MUSE 独立审校的修订（用户拍板口径）。

口径（用户 2026-12-12 拍板）：
  - Perception → 感知（Bethesda 官方/2.8 新文本），旧文本 20 键随之改；
  - 巧手摄像先生 13 组同句重译 → 统一到旧译；
  - 修订范围 = 机械项 + 明确误译；
  - 数字与汉字间空格统一按旧文本惯例去掉（方括号标签内保留，以免 [+14 居民] 变挤）。

输入/输出：data/translations.json（权威表）；跑完重建 data/en_zh_pairs.tsv
与 data/translations.tsv（两者均为派生物）。
"""
import json
import os
import re
import subprocess
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
JSON = os.path.join(ROOT, "data", "translations.json")
TSV = os.path.join(ROOT, "data", "translations.tsv")

# 逐条修订：key -> (旧值, 新值)。旧值用于断言，防止上下文漂移后误改。
FIXES = {
    # —— 机械项 ——
    "OELoc_SSA_EventRare_006_ChoiceADescription": (
        "[i][12FF15]为了科学，也为了耐力！[/i]\n\n   [0ECC11]   [+耐力]  [避难所受辐射]  [RADAWAY]",
        "[i][12FF15]为了科学，也为了耐力！[/i]\n\n   [0ECC11]   [+耐力]  [避难所受辐射]  [消辐宁]",
    ),
    "OELoc_SSA_EventRare_006_ChoiceBDescription": (
        "[i][12FF15]说不定还能有点提升？[/i]\n\n   [0ECC11]   [RADAWAY]  [居民受辐射]  [-幸福度]",
        "[i][12FF15]说不定还能有点提升？[/i]\n\n   [0ECC11]   [消辐宁]  [居民受辐射]  [-幸福度]",
    ),
    "QuestLoc_SSA_Diplomatic_Room1_Question_Line1_Choice0": (
        "<LIE> 我尝过了。樱桃味的。",
        "<撒谎> 我尝过了。樱桃味的。",
    ),
    "Message_Tutorial_67": (
        "如果不需要任何新居民，您可以{关闭}{广播站}的对外召唤功能，但其仍能在避难所内部播放广播，提升居民{幸福度}。",
        "如果不需要任何新居民，您可以{关闭}{广播室}的对外召唤功能，但其仍能在避难所内部播放广播，提升居民{幸福度}。",
    ),
    "Achievement_Xbox_Description_16": (
        "在美发室里改变10个居民的外形",
        "在美发店里改变10个居民的外形",
    ),
    "Achievement_Xbox_Completed_16": (
        "在美发室里改变了10个居民的外形",
        "在美发店里改变了10个居民的外形",
    ),
    "OELoc_StatusText_Outfit": ("+服装", "+装备"),
    "Weapon_Name_LaserPistol_Tuned": ("调谐激光手枪", "调谐型激光手枪"),
    "QuestLoc_ADeliciousTrailofDanger_Conversation_1_NPCStart_3": (
        "最后一次看到它，它正在狼吞虎咽地吃着索尔斯伯利牛肉饼，肉汁溅得到处都是……",
        "最后一次看到它，它正在狼吞虎咽地吃着索尔兹伯里牛排，肉汁溅得到处都是……",
    ),
    "QuestLoc_GameShowGauntletB_Conversation_1_Team_3": ("派普怀特。", "派普·莱特。"),
    "QuestLoc_GameShowGauntletI_Conversation_2_Team_3": ("巧手先生噶抓。", "嘎抓。"),
    "OELoc_SSA_Event_018_Description": (
        "我们发生了辐射泄漏！这是坏消息。好消息是，我们能用一部分水来清理，还能顺便生产辐射治疗包。",
        "我们发生了辐射泄漏！这是坏消息。好消息是，我们能用一部分水来清理，还能顺便生产消辐宁。",
    ),
    "Shop_SeasonPass_ShelterShowA_Premium_Description": (
        "将赛季通行证提升至新高度。获得普通通行证全部权益，外加以下内容：25枚赛季徽章、全新的巧手摄像先生助手、新的滚轮鱼宠物、传奇缅因猫、幸运正装、专家飞行服、重型避难所连身衣、屠刀、“吐铅者”旋转机枪，以及7500瓶盖。",
        "将赛季通行证提升至新高度。获得普通通行证全部权益，外加以下内容：25枚赛季徽章、全新的巧手摄像先生助手、新的滚轮鱼宠物、传奇缅因猫、幸运正装、专家飞行服、重型避难所连身衣、屠刀、“吐铅者”旋转机枪，以及7,500瓶盖。",
    ),
    "Shop_SeasonPass_Premium_Description": (
        "将赛季通行证提升至新高度。获得普通通行证全部权益，外加以下内容：25枚赛季徽章、凯特和泽克、T-60f 动力装甲、重型战斗甲、指挥官制服、2个宠物笼子、辐射极琉矿加特林激光枪，以及5000瓶盖。",
        "将赛季通行证提升至新高度。获得普通通行证全部权益，外加以下内容：25枚赛季徽章、凯特和泽克、T-60f 动力装甲、重型战斗甲、指挥官制服、2个宠物笼子、辐射极琉矿加特林激光枪，以及5,000瓶盖。",
    ),
    "Outfit_Description_Vault66Suit": ("66号避难所的标配制服。", "66号避难所的标准连身衣。"),
    "Outfit_Description_Vault99Suit": ("99号避难所的标配制服。", "99号避难所的标准连身衣。"),
    # —— 明确误译 ——
    "Outfit_Description_ScribeRobe": (
        "被钢铁兄弟会里最棒最闪耀的人穿过。",
        "钢铁兄弟会精英们的制服。",
    ),
    "Speech_Conversation_NPC2_Topic14_Response3": (
        "想要一位名作家。他可以给我的自传起名：“居民：酷炫人生侧写”。",
        "想要一位名作家。他能为我的传记执笔：“居民：酷炫人生侧写”。",
    ),
    "MrHandycamDialog_Wasteland_66": (
        "哦，看哪，一个旧篮球场。这运动不适合我，我没有衬衫，也没有皮肤。",
        "哦，看哪，一个旧篮球场。这运动真不适合我。分队不是穿衫就是光膀子，我两样都没有。",
    ),
    "OELoc_SSA_Contest_037_ChoiceBReaction": (
        "可我是这座避难所的金童！我本来就要赢了！！！",
        "可我是这座避难所的宠儿！我本来就要赢了！！！",
    ),
    "OELoc_SSA_Event_060_ChoiceADescription": (
        "[i][12FF15]有人说是人情，有人说是操控，但真正能把事办成的，是影响他人的本事。[/i]\n\n   [0ECC11]   [+魅力] ",
        "[i][12FF15]有人说是人脉，有人说是操控，但真正能把事办成的，是影响他人的本事。[/i]\n\n   [0ECC11]   [+魅力] ",
    ),
    "OverseerEvent_EvictDesc": (
        "被驱逐后，所选居民装备的武器、护甲和宠物将返还至你的库存。\n\n确定要驱逐{0}吗？",
        "被驱逐后，所选居民身上的武器、装备和宠物将返还至你的库存。\n\n确定要驱逐{0}吗？",
    ),
    "QuestLoc_HumansLikeUs_QuestLongDescription": (
        "有好几份报告说，在离这里不远的废土上有奇怪的光在盘旋。灯光聚集在一个废弃的旧矿井上。我们需要在外星访客的谣言开始传播之前进行调查！",
        "有好几份报告说，在离这里不远的废土上有奇怪的光在盘旋。灯光聚集在一座废弃的旧矿井上空。我们需要在外星访客的谣言开始传播之前进行调查！",
    ),
    "Help_Page10_BottomText": (
        "提示：如果储藏空间不够，您可以升级您的储藏室，建造更多的储藏室，给您的居民穿戴装备或是卖掉它们。",
        "提示：如果储藏空间不够，您可以升级或增建储藏室，把物品装备给居民，或者直接卖掉。",
    ),
    "QuestLoc_SSA_Diplomatic_Room3_Question_Line1_Answer1": ("他有一颗老灵魂。", "他少年老成。"),
    "QuestLoc_SSA_Drills_Charisma_1_Room2_Question_Line4": (
        "我果断又精准。你最后只会变成剪辑室地板上的废片。",
        "我果断又精准。你最后只会被剪掉。",
    ),
    "QuestLoc_SSA_Drills_Perception_2_Room0_Question_Line1_Answer0": (
        "不对，错得离谱！你脑子里的灯还亮着吗？好吧，感谢参与！",
        "不对，错得离谱！你脑子还转得动吗？好吧，感谢参与！",
    ),
    "Weapon_Description_AlienBlaster": (
        "一种外星起源的先进技术武器。",
        "来自外星的高科技武器。",
    ),
    "Speech_Room_SomeoneUnhappy_WaterPlant": (
        "要是我们有技术能清除……你这个杂质……就好了。",
        "要是我们有技术能净化……你……就好了。",
    ),
}

HANDYCAM_IDX = [8, 48, 54, 56, 65, 68, 83, 85, 91, 92, 94, 96, 98]
TAG_RE = re.compile(r"\[[^\]]*\]")


def strip_digit_spaces(text):
    """去掉方括号外、汉字与数字之间的半角空格（旧文本惯例）。"""
    parts = TAG_RE.split(text)
    tags = TAG_RE.findall(text)
    for i, seg in enumerate(parts):
        seg = re.sub(r"(?<=[\u4e00-\u9fff]) (?=\d)", "", seg)
        seg = re.sub(r"(?<=\d) (?=[\u4e00-\u9fff])", "", seg)
        parts[i] = seg
    out = []
    for i, seg in enumerate(parts):
        out.append(seg)
        if i < len(tags):
            out.append(tags[i])
    return "".join(out)


def save_tsv(path, table):
    with open(path, "w", encoding="utf-8") as f:
        for k, v in table.items():
            parts = v.split("\n")
            f.write(k + "\t" + parts[0] + "\n")
            for x in parts[1:]:
                f.write(x + "\n")


def main():
    with open(JSON, encoding="utf-8") as f:
        cn = json.load(f)
    orig = dict(cn)

    # 1) Perception → 感知（仅旧文本含「观察力」的 20 键）
    for k, v in cn.items():
        if "观察力" in v:
            cn[k] = v.replace("观察力", "感知")

    # 2) 巧手摄像先生 13 组同句重译 → 复用旧译（巧手先生版）
    for i in HANDYCAM_IDX:
        new_key = f"MrHandycamDialog_Wasteland_{i}"
        old_key = f"MrHandyDialog_Wasteland_{i}"
        cn[new_key] = cn[old_key]

    # 3) 逐条修订（带旧值断言）
    for k, (before, after) in FIXES.items():
        cur = cn[k]
        assert cur == before, f"{k} 旧值与预期不符:\n{cur!r}\n!=\n{before!r}"
        cn[k] = after

    # 4) 汉字-数字空格归一（跳过已人工处理的键，避免冲突）
    sp = 0
    for k, v in cn.items():
        if k in FIXES:
            continue
        nv = strip_digit_spaces(v)
        if nv != v:
            sp += 1
            cn[k] = nv

    changed = [k for k in cn if cn[k] != orig[k]]
    print(f"translations.json: {len(cn)} 键，改动 {len(changed)} 键（其中空格归一 {sp} 键）")
    with open(JSON, "w", encoding="utf-8") as f:
        f.write(json.dumps(cn, ensure_ascii=False, indent=1) + "\n")

    # 5) 重建两个派生物
    subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "make_pairs.py"), ROOT],
                   check=True)
    save_tsv(TSV, cn)
    print(f"translations.tsv 已重建: {TSV}")


if __name__ == "__main__":
    main()
