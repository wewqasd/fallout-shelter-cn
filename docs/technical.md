# 汉化技术手册

> 本文档说明本汉化项目的工作原理，覆盖：**解包与数据提取、中文字体构建与注入、
> 翻译写回、资源压缩与打包**。面向想了解实现细节或复现构建流程的开发者。
>
> 相关文件：`src/fs_cn/patcher.py`（手术核心）、`scripts/extract_i2.py`（提取）、
> `scripts/build_font.py`（字体构建）、`tools/build_exe.spec`（EXE 打包）。

---

## 1. 总览：data.unity3d 是什么

- 游戏的文本、字体、界面组件全部打包在单个 **UnityFS bundle** `data.unity3d`（481 MB，LZ4 压缩）里。
- 汉化的思路是**直接改写这个文件**：定位文本对象 → 替换为中文 → 原样 LZ4 存回，不依赖运行时 hook。
- 解析工具是 **UnityPy 1.25.3**（`pyproject.toml` 已固定版本，Windows 侧另有 cp312 wheel）。

### 1.1 UnityFS 文件格式（二进制布局）

```
[magic "UnityFS" 6B][version int32]
[unity_version 字符串（\0 结尾，如 "6000.0.58f1"）]
[unity_revision 字符串（\0 结尾）]
[file_size int64]
[compressed_block_info_size int32][uncompressed_block_info_size int32]
[flags int32]          # 低 6 位 = block info 压缩类型：0=none 1=lzma 2=lz4 3=lz4hc 4=zlib
[block_info 数据]      # 按 flags 压缩；解压后见 1.2
[数据区：blocks 依次存放]
```

### 1.2 块与目录（block info 解压后）

```
[block_count int32]
[blocks: block_count × {uncompressed_size int32, compressed_size int32, flags uint16}]
[directory_count int32]
[directory: directory_count × {offset int32, size int32, type int32, path_id int32}]
```

- 数据区按 blocks 顺序存放，每块按自身 flags 压缩（本项目为 LZ4）；
- **directory 是对象索引**：`path_id` = 对象 id（pid），`offset/size` 指向数据区内该对象的序列化字节；
- 每个对象数据 = `[int32 size][序列化字节]`。

### 1.3 对象序列化：typeless（本项目核心经验）

- Unity 5.5+ 默认**不把类型树写进 bundle**（typeless）——对象字节没有字段名，只有按类型树布局的裸数据；
- 要"读懂"字段需要类型树：UnityPy 用 `resources/lzma.tpk` 类型树数据库生成（Windows 打包时 tpk 必须随 EXE 内嵌，见第 7 章）；
- **本项目绕开类型树**：MonoBehaviour 一律 `get_raw_data()` 拿原始字节，按**内容特征 + 手工校准的字节布局**定位字段（I2 term 表、UILabel 布局、FontManager 引用），改写后 `set_raw_data()` 写回——零 typetree 依赖，这也是版本自适应的根基；
- 对象引用（PPtr）= `{fileID int32, pathID int64}`：fileID=0 指本文件，>0 指 external（按 `assets_file.externals` 顺序）。

### 1.4 多 assets 文件组织

- 一个 bundle 可含多个 serialized file，UnityPy 里用 `o.assets_file.name` 区分：
  `resources.assets`（主资源，I2 文本在此）、`globalgamemanagers`（全局设置）等；
- 跨文件引用走 externals（PPtr fileID > 0）；`cls_of()` 判断 MonoBehaviour 的脚本类名时
  需要同时查本文件 MonoScript 表与 external 的 globalgamemanagers（见 patcher.py）。

### 1.5 两版游戏差异（Steam / 安卓）

| 项 | Steam 版（本项目目标） | 安卓版（译文来源） |
|---|---|---|
| 载体 | `data.unity3d`（UnityFS/LZ4，481MB） | APK 内 `assets/bin/Data/bed523bd…`（6.9MB） |
| 引擎 | Unity 6000.0.58 | Unity 6000.0.66（IL2CPP） |
| I2 term | 17182 条，6 语言列（en/es/fr/it/de/ru，无中文） | 11876 条，7 语言列（cn=lang[6]） |
| 中文字体 | 无（英文 TTF） | 内置优化思源黑体（`NotoSansSC_sdf32_optimized_12k_lz4_2020`） |

安卓版官方中文即翻译表 85% 的来源；其内置优化字体是 `noto_sans_sc_cn.ttf` 的基底源头。

## 2. 解包与数据提取

### 2.1 加载 bundle

```python
import UnityPy
env = UnityPy.load("data.unity3d")
objs = list(env.objects)          # 全部对象（MonoBehaviour / Font / MonoScript …）
```

`o.type.name` 区分对象类型；MonoBehaviour 的原始字节用 `o.get_raw_data()`，
改写后要用 `o.set_raw_data(bytes)`（`current_raw()` 辅助函数处理两种情况）。

### 2.2 文本在哪：I2 LanguageSource

两版游戏（Steam / 安卓）都用 **I2 Localization** 插件存文本。Steam 版全部 17182 条文本
在**一个** 7.4 MB 的 MonoBehaviour 里（pid≈20953，resources.assets），二进制布局：

```
[int klen][key(ascii)][对齐4][flags+category][int langcnt]
[langcnt × [int len][utf8 值][对齐4]]
[2 × [int cnt][cnt × int]]      # 每条 term 尾部的两个 int 数组
```

- 语言槽 6 列：en/es/fr/it/de/ru（**无中文**），写回时全槽写中文，天然抗语言列顺序变化。
- 解析难点：`flags+category` 字段**长度可变**（0–2 个 int），位置不确定 →
  不能固定偏移解析，必须用**扫描式解析**（见 2.4）。

### 2.3 定位：内容锚点（pid 无关）

不硬编码 path_id（对象 id 随版本/平台变化），而是**扫描内容特征**：

- 主锚点：`Achievement_Xbox_Completed_01`（term key 字节），命中后取含该字节的最大对象；
- 备选锚点：`ActivateRewards` / `Attention` / `Baby_NewBabyArrived`（版本更新若删了主锚点依次尝试）；
- 对象必须是 MonoBehaviour 且原始字节中包含锚点。

### 2.4 扫描式解析（最稳）

`parse_terms()`：从锚点往前 4 字节开始，逐条读 `[klen][key]`，key 对齐 4 后
在 **200 字节窗口内**用 `try_parse_langcnt()` 试探候选偏移——先要求"后面跟合法 key"
（need_key=True），失败再放宽（need_key=False）。合法性校验：

- `1 ≤ langcnt ≤ 40`；每条语言值 `0 ≤ len ≤ 100000` 且不越界；
- 尾部两个 int 数组 `0 ≤ cnt ≤ 5000` 且不越界；
- key 只含可见 ASCII（32–126）。

任意一条 parse 试探通过即按该布局读整条 term，循环直到 key 不合法为止。

### 2.5 提取脚本用法

```bash
python scripts/extract_i2.py <data.unity3d> <out.json>
# 输出 {key: [6 语言值]}，即 data/i2_dump.json（EN 源，基准参照）
```

- `data/translations.json`：**权威翻译表** {key: 中文}（17182 键），
  `fs_cn.patcher` 写回时使用；`.tsv` 为同内容编辑用表格（两者必须保持同步）。
- **TSV 多行值格式（"无 tab 续行"）**：值含换行时，`key<TAB>首段` 起一行，
  后续每段（含**空段落**，即 `\n\n` 中的空行）各占一行、不带 tab；
  解析时把续行（含空行）用 `\n` 拼回原值——**空行绝不能丢弃**，否则 `\n\n`
  会退化成 `\n`。校验同步性时必须保留空行参与对比（踩坑：曾误报 66 键差异，
  实为解析器丢空行）。
- `data/i2_dump.json`：I2 全量 dump（EN+5 语言，索引 0 = EN），
  用于前置校验的 EN 基准与"包内 EN 是否变化"的版本情报比对。

## 3. 中文字体：构建、压缩与注入

### 3.1 基底与压缩

- 基底是**国服官方思源黑体（Noto Sans SC，SIL OFL 1.1，允许自由再分发）**，
  已做字形子集化与优化（覆盖简体常用字 + 游戏文本用字），成品
  `assets/noto_sans_sc_cn.ttf` 10.6 MB（upem 1000，TrueType glyf）。
- **子集化基底不在本仓库**（约 6 MB 的 `cjk_font_v5_official.ttf` 已归档）；
  公开复现需自行准备 OFL 思源黑体基底，或直接使用 Release 附带的成品字体。

### 3.2 PUA 手柄按键字形（本字体最大特色）

游戏文本里的按键标记 `[A]~[DD]`（共 16 种：A/B/X/Y/LT/RT/LB/RB/CV/MN/L/R/DL/DR/DU/DD）
原本由运行时组件 ReplaceButtonImages 渲染成手柄图标。汉化后该机制不再生效，
因此**直接在字体里造了 16 个 PUA 字形**：

| 标记 | 码位 | 标记 | 码位 |
|---|---|---|---|
| `[A]` | U+E000 | `[CV]` | U+E008 |
| `[B]` | U+E001 | `[MN]` | U+E009 |
| `[X]` | U+E002 | `[L]` | U+E00A |
| `[Y]` | U+E003 | `[R]` | U+E00B |
| `[LT]` | U+E004 | `[DL]` | U+E00C |
| `[RT]` | U+E005 | `[DR]` | U+E00D |
| `[LB]` | U+E006 | `[DU]` | U+E00E |
| `[RB]` | U+E007 | `[DD]` | U+E00F |

译文中出现 PUA 字符时**绕过 ReplaceButtonImages**，直接由字体渲染图标。
字形设计：实心圆盘 + 镂空字母/三角（二次贝塞尔圆弧常数 0.9142，实心 CW / 镂空 CCW），
字母轮廓借自 DejaVuSans 按中心对齐缩放，方向键为指向性镂空三角。

### 3.3 构建脚本

```bash
PYTHONPATH=.pylibs python scripts/build_font.py
# 需要: assets/cjk_font_v5_official.ttf（基底，已归档）+ 系统 DejaVuSans.ttf
# 产出: assets/noto_sans_sc_cn.ttf（含自带验证：16 个 PUA cmap 齐全、FF00-FF0F 字形与基底一致）
```

脚本用 fontTools 在基底 glyph 表上追加 `uniE000..uniE00F`，cmap 挂 (3,1)/(3,10) 两个子表，
并补 vmtx 竖排度量。**验证断言**确保 PUA 字形与基底字形不冲突。

### 3.4 注入：替换 7 个 Font 对象

```python
for fobj in objs:
    if fobj.type.name == 'Font':
        fo = fobj.read()
        fo.m_FontData = list(font_bytes)   # 原版英文 TTF（FuturaStd 等，28~128KB）→ CJK
        fo.save()
```

原版有 7 个 Font 对象（FuturaStd/monofonto 等英文 TTF），全部替换为同一个 CJK 字体字节。

### 3.5 FontManager 清理

按 MonoScript 类名定位 FontManager（`m_ClassName` 映射，pid 无关），
把 `customFonts` 列表里**非空 PPtr 引用置零**（原版 13 个引用、11 个非空），
让游戏只走动态 TrueType 路径，避免字体渲染回退到英文。

### 3.6 UILabel 渲染路径"钉死"（对标竞品 forced/assigned，零 typetree 依赖）

NGUI UILabel 的 MonoBehaviour 字节布局（6000.0.58 离线校准）：

```
[16B header][12B m_Script][m_Name str][基类 UIRect/UIWidget = 132B]
[mFontTypografy 12B][mTrueTypeFont 12B][mText str][…20 个字段 136B…][mForceTrueTypeFont 4B]
```

两步操作（常量 `_BASE_CLASS_FIELD_LEN=132`、`_FORCE_AFTER_TEXT=136`）：

1. **force**：`mForceTrueTypeFont` 0→1，强制标签走 TrueType 动态字体（= 已替换的 CJK）；
   实测 **2807 个**标签。
2. **assign**：`mTrueTypeFont` 空引用的标签，指派该 asset 内**频次最高的字体**
   （dominant，即已 CJK 化的 Font 引用）；实测 **29 个**。

安全机制：bool 只认 {0,1}、fileID 必须落在合法范围（0=本 asset，1..N=external），
结构校验不过的标签**跳过并计数，绝不写坏字节**；若将来 NGUI 布局变化，
功能自动退化（校验全失败 → 跳过），不会破坏文件。

## 4. 翻译写回与前置校验

### 4.1 写回逻辑（fs_cn.patcher.patch_bundle）

| 情形 | 行为 |
|---|---|
| term 名匹配 | 全语言槽写中文（2.8.0：17182 条中的 17176 条） |
| 表有、包无（旧 term 被删/改名） | 默认**中止**；`--allow-unmatched` 跳过并汇报 |
| 包有、表无（版本新增 term） | **保留原文英文**，`fallback` 计数汇报 |
| 包内**本来没有**、需要补进去的新增词条（`data/extra_terms.json`） | **追加新 term** 并同步 term 计数，`added` 计数汇报（见 4.3） |
| 原文本身为空串 | 同样计入 `fallback`（2.7.0 有 6 条，如 `Speech_Room_SomeoneHappy1`、
`MrHandyDialog_StorageRoom_01`；游戏内本就是空，无内容可译） |
| 换行/按键标记/括号文本与包内 EN 差异 | **仅警告**（设计内自适应，见 4.2） |
| FontManager/UILabel/静态标签/REACH NOW 找不到 | **警告不中止**（结构可能已变，自动退化） |

改写采用"头 + 逐条重建 + 尾"拼接，逐条 `rebuild_term()` 后
`obj.set_raw_data(bytes)` 整体回写。

### 4.2 前置校验：唯一硬中止 = `{0}` 占位符不一致

- **硬项**：译文与包内 EN 的 `{x}` 占位符集合不一致 → 中止（真结构损坏信号）。
- **警告项**（设计内自适应，不中止）：
  - 换行段数不同（翻译时有意合并/拆分）；
  - 按键标记：EN 的 `[A]~[DD]` 在译文中应被 PUA 字形替代或删去，否则警告；
  - 括号 token 差异（如 `[Content line 2]` → `[内容线2]`）。
- **版本情报**：包内 EN 与基准 `i2_dump.json` 有差异的 term 数 → `en_changed`
  汇报（游戏可能已更新）。校验基于**包内实际 EN**，所以版本更新后依然准确。

### 4.3 版本增量（2.8.0）

2.8.0（2026-12-10）把 I2 表从 14,073 条扩到 17,182 条：**新增 3,109 条、删除 0 条、英文改动 7 条**。
新增全部属于新赛季 `ShelterShowA`（The Vault Games）：`QuestLoc` 1,698（Drills/Victory/Diplomatic 等）、
`OELoc` 1,114（39 场 Contest、Event、Meet）、`MrHandycamDialog` 185、以及装备/UI/主题等。
旧译文零失效，因此版本升级只需增量翻译；`data/i2_dump.json` 已更新为 2.8.0 全量 dump（17,182 键）。

### 4.4 新增词条：补「原版就没有」的 term（extra_terms）

有些界面文本**不是**直接取表里的词条，而是由代码拼出 term 名再查表；表里没有就
回退打印内部标识。典型例子是每日/每周目标的「敌人名」占位符：

```csharp
// RequirementKillEnemy.ExtraParameters()（Assembly-CSharp 反编译）
array[0] = ScriptLocalization.Get(m_enemyTypeTarget.ToString() + "_Name_Plural"); // 目标数 >1
array[0] = ScriptLocalization.Get(m_enemyTypeTarget.ToString() + "_Name");        // 目标数 =1
if (string.IsNullOrEmpty(array[0])) array[0] = m_enemyTypeTarget.ToString();      // ← 泄漏点
```

- `EEnemyType` 里 `Scorched / Securitron / Enclave / EnclaveSecurity / EnclavePowerArmor /
  Gen1Synth / Gen2Synth / QuestMeleeScorched / QuestGunnerScorched / QuestHeavyScorched`
  这 10 个枚举值在原版 2.6.0 / 2.7.0 以及官方安卓中文包里**都没有** `_Name` / `_Name_Plural`
  词条（其余 10 种敌人都有，如 `Ghoul_Name` / `Ghoul_Name_Plural`）；
- 因此 `m_isRandom` 的击杀目标随机到这些敌人时，游戏就打印枚举名本身
  （如「不用武器消灭13个QuestMeleeScorched」）——**与语言/汉化无关，英文原版同样如此**；
- 汉化包可以直接**补上这些 term**：`data/extra_terms.json`（`{"<term>": "中文"}`，
  以 `_` 开头的键是注释）由 `rebuild_i2_table` 追加进表，查找即可命中。

实现要点（`src/fs_cn/patcher.py::rebuild_i2_table`）：

| 点 | 做法 | 原因 |
|---|---|---|
| 插入位置 | **插在第一条 term 之后**，不追加到表尾 | `parse_terms` 对「最后一条 term」只能做无后继 key 的宽松试探；表尾插入会让最后一条 term 的 flags/category 边界漂移，破坏二次汉化的幂等性 |
| 结构模板 | 克隆包里第一条 **空 category** 的 term 的 `flags+category` 与尾部两个 int 数组 | 实测各 term 的 category 不同（如 `NewVegasB_26_09-…`），空 category 与 `Ghoul_Name` 一致最稳 |
| term 计数 | 同步改写 header 里 `first-4` 处的 `int32` 计数（Unity 的 `List<TermData>` 计数） | 不改计数，游戏只读到原条数，新词条等于没写 |
| 已存在同名 term | 以 `translations.json` 为准，本表仅作覆盖值 | 将来官方补了词条，仍可被汉化覆盖，不会重复插入 |

离线回归：`python tests/test_extra_terms.py`（合成最小 I2 blob 验证插入/计数/尾部/幂等）；
成品校验：`python tools/verify_bundle.py <data.unity3d> data/translations.json`
（会同时核对 `extra_terms.json` 是否全部写入）。

## 5. 其他手术

- **REACH NOW → 立即到达**：等长 16 B 块替换（`[int len][bytes][pad]` 两版等长，内容定位）。
  注意 I2 表里的 `Button_QuantumSkip` 由翻译写回步骤处理，两处译文必须一致（均用「立即到达」）；
  本节处理的是 UI 上另有的一处硬编码 UILabel（level254），I2 够不着。
- **静态标签 9 个**：SPIN/SCIENCE SPIN/CAPITALIST SPIN/Lucky Spin/EXPERIMENTAL VAULTS/
  GO TO EXPERIEMNTAL VAULT/GO TO STANDARD VAULT/WELCOME TO/ARE YOU SURE YOU\nWANT TO LOGOUT?
  在 UILabel 的 mText 里做 UTF-8 长度+padding 原位替换。**对象字节长度会变**
  （中英文编码长度不同，4 字节对齐 padding 需重算），靠 `m_Name` 之外的字段偏移不受影响。
- **机器人变体显示名 4 个**（`UniqueMrHandyData`，sharedassets261.assets）：
  Mr. Handy→巧手先生 / Snip Snip→咔嚓先生 / Curie→居里 / Victor→维克托。
  这些对象的显示名**硬编码在数据里、不走 I2 表**，而 I2 另有一套译好的 `*_Name` 键，
  两套并存会导致同一机器人在不同界面显示不同名字。

  ```
  m_GameObject PPtr(12) + m_Enabled(4) + m_Script PPtr(12) = 28
  → m_Name（内部标识，如 l_mrhandy / L_SnipSnip —— **必须保留**，游戏可能用它识别变体）
  → 显示名字段 ← 只改这里（UTF-8 长度 + 4 字节对齐 padding 重算）
  → 颜色 / 抽取概率（0.92 / 0.08，与 I2 的 MrHandy_ContentOdds 对应）
  ```

  实测：3 个对象长度不变，Victor 因「维克托」比「Victor」长 4 B 而对象增长 4 B，无副作用。


## 6. 保存与体积

```python
env.save("lz4", outdir)    # 或 "none" 兜底（防 MemoryError）
```

- packer 默认 **lz4**：原版 481 MB → 汉化成品约 **530 MB**（中文字体 + 更长文本）。
- **坑**：UnityPy 输出文件名 = `ntpath.basename(src)`，不是固定 `data.unity3d`；
  `patch_bundle` 保存后按实际产物 `shutil.move` 到目标路径（v5.13 修复过此 bug）。

## 7. EXE 一键汉化（PyInstaller 打包）

- 入口：**`src/fs_cn_main.py`**（包外启动脚本，转调 `fs_cn.gui.main()`；GUI 含
  `--selfcheck` 无头自检）；spec：`tools/build_exe.spec`（SPECPATH 相对路径，任意 cwd 可打包）。
- ⚠️ **PyInstaller 入口坑**：包内模块（fs_cn/gui.py 等）用相对导入，**绝不能直接作为
  Analysis 入口脚本**——EXE 以顶层脚本运行时相对导入崩
  （`attempted relative import with no known parent package`）。入口必须放在包外
  （`src/fs_cn_main.py`），以绝对导入转调包内 main（ded4730 重构曾踩此坑，
  v1.0 Release EXE 实测自检报错后修复）。
- **CI 打包**：`.github/workflows/build_exe.yml` —— GitHub Actions windows-latest
  云端打包（手动触发或发 Release 自动），打包后自动跑 `--selfcheck` 并输出 md5，
  可上传 Release 附件。手动触发时可填 `release_tag`，CI 产物会**直接**上传到该
  Release（发布不再需要从本地机器上传任何文件）。
- **内嵌资源**：翻译表 + EN 源 + 字体 + UnityPy（含 Boost pyd 与 `resources/lzma.tpk`，
  tpk 需在 spec 里手动加 datas）。
- 用户动作：双击 → 自动定位游戏目录（Steam libraryfolders.vdf / 注册表 / 常见路径）
  → 备份 `data.unity3d → data.unity3d.bak.v5` → 汉化；「一键还原」随时恢复。
- **内存与退出**：汉化期间峰值内存 1.5–2.5GB 属正常（481MB 原版解压 + 对象树）；
  完成后进程内 `del` + `gc.collect()` 回收。GUI 所有出口（关窗 / selfcheck /
  mainloop 结束）均 `os._exit(0)` 强制结束进程——tkinter + PyInstaller windowed
  下若不强制退出，Tcl/Tk 资源会使解释器挂起（任务管理器残留、内存不归还）。
  窗口关闭拦截（WM_DELETE_WINDOW）：汉化进行中先确认再强退（中断产物可能不完整，
  有 .bak.v5 兜底还原）。
- 打包（本地与 CI **同一个入口**，Windows 侧 Python 3.12.10）：
  ```bat
  py -3.12 -m pip install -r tools\requirements-exe.txt
  tools\build_exe.bat --ci
  ```
  `build_exe.bat` 内部固定 `PYTHONHASHSEED` 与 `SOURCE_DATE_EPOCH`，并打印
  MD5/SHA256；CI 只负责「装锁定依赖 → 调这个 bat」，不自己写 PyInstaller 命令，
  避免两处逻辑漂移。

### 7.1 构建可复现性：本地 vs GitHub Actions

一句话结论：**业务内容逐字节相同；EXE 整体 md5 不同，差异 100% 来自构建机的
操作系统运行库，账目可完全对平。**

让两边尽量靠拢的四个开关（缺任一个都会漂）：

| 开关 | 不固定会怎样 |
|---|---|
| `tools/requirements-exe.txt` 全量锁定 | Pillow / brotli / fsspec 是 UnityPy 的**传递依赖**且会被打进 PYZ，只锁顶层包 → 每次安装解析到不同版本 |
| `setup-python: 3.12.10` | 解释器补丁版本不同 → `python312.dll` 与内嵌字节码不同 |
| `SOURCE_DATE_EPOCH=<commit 时间>` | PyInstaller 默认把**当前时间**写进 PE 头 TimeDateStamp（源码注释原话 "increase entropy"）→ 同一份代码每次 md5 都变 |
| `PYTHONHASHSEED=0` | `base_library.zip` 的 155 个 stdlib 模块按 str 哈希序写入 → 顺序随机，内容全同但字节全乱 |

实测记录：

| 对比 | 结果 |
|---|---|
| 同一台机器连续两次（commit `3f9e212`） | md5 均 `2a5f286658eaec1b91ae824f6a1c1fbd`，字节数相同 → **同机可复现** |
| 本地 vs CI（同 commit `1185e6a`） | CI 34,061,807 B `3df58f5d…`；本地 33,848,227 B `880f4976…` → **md5 不同，差 213,580 B** |

> 注意：`SOURCE_DATE_EPOCH` 取 commit 时间，所以 **md5 只在同一 commit 上可比**；
> 换 commit（哪怕只改文档）也会变。

用 `python tools/compare_exe.py CI.exe 本地.exe` 逐成员拆解（CArchive 共 1049 成员）：

| 项 | 结果 |
|---|---|
| PYZ 内 669 个 Python 模块 | **669 个逐字节相同**（本项目代码 + UnityPy 等三方库） |
| 翻译表 / 字体 / EN 基准 / `python312.dll` / `UnityPy/resources/*.tpk` | 逐字节相同 |
| `base_library.zip`（155 个 stdlib 模块） | 固定 hashseed 后逐字节相同（未固定前顺序全不同） |
| PE 头 TimeDateStamp | 固定后两边相同（`1792790207`） |
| 内容不同的 40 个成员 | 全是 `ucrtbase.dll`、`MSVCP140.dll`、`api-ms-win-*.dll` |
| 仅 CI 有的 4 个成员 | 同上的 apiset 存根（本机 UCRT 较老，没这几个） |

这 44 个文件确实是**构建机 `C:\Windows\System32` 的原件**：本地 EXE 内的
`ucrtbase.dll` 与本机 `System32\ucrtbase.dll` md5 完全相同（`dcea8983b7802599`），
`MSVCP140.dll`（`4796bb351c00d477`）、`api-ms-win-core-synch-l1-1-0.dll` 同理。
体积差也能对平：归档满足 `archive_len = Σ成员压缩长度 + TOC 长度 + 88`，两边各自成立；
差值 213,580 B = `ucrtbase.dll`（CI 大 155,498）+ 4 个 apiset 存根（CI 大 30,558）
+ 另外 38 个 apiset 尺寸差（CI 大 27,268）− `MSVCP140.dll`（本地大 17,435）
+ TOC 多 4 条目（256）。

**所以跨机器 EXE 不可能 md5 相同**——这是 PyInstaller 打包 Windows 运行库的固有行为，
不是构建配置没锁好。要硬凑只能把这些系统 DLL 从 `a.binaries` 剔除，但那会让没装
VC++ Redist 的用户直接启动失败，得不偿失。**`data.unity3d` 则是完全确定性的**
（同一原版包 + 同一程序，任何机器逐字节相同），所以版本一致性以它为准。

## 8. 验证链路（改动核心后必做）

1. 构建后 md5 对比预期（v5.13 = `9a2eab7bcd29b5cd2a698ba6231e049a`）；
2. 冻结 EXE `--selfcheck` 输出 md5 == 源码构建 md5（确定性验证）；
3. 幂等：对已汉化包重跑，输出 md5 不变；
4. UI 状态抽查：全部 UILabel force=1、无空字体引用；
5. 改了打包配置/升级依赖时，跑一次
   `python tools/compare_exe.py <CI产物> <本地产物>`，确认「PYZ 模块全同、
   差异只剩系统运行库」，见 §7.1。

## 9. 版本自适应一览

| 层 | 定位方式 | 版本变化时 |
|---|---|---|
| I2 LanguageSource | 内容锚点（主+3 备选） | 换锚点继续找，找不到报错 |
| FontManager | MonoScript 类名 | 类名变了 → 警告跳过 |
| 字体/静态标签/REACH NOW | 内容字节 | 内容变了 → 警告跳过 |
| UILabel 渲染钉死 | 字节布局 + 安全校验 | 布局变了 → 自动退化跳过 |
| 翻译写回 | term 名匹配 + 前置校验 | 新增 term 保英文，删除 term 可跳过 |
