# IDCP Move-in / Provisioning 模組 — 資料 Schema 與驗證規格

> 交付給 Claude Code 實作用。對齊 IDCP 既有的 NetBox 風格 model（Django / NetBox plugin）。
> 範圍：rack / server / move-in / IP 配置 / PDU / CDU / storage，併櫃型式以「資料驅動」方式保留彈性。

---

## 0. 命名注意（NetBox 對齊）

NetBox 的舊 `RackGroup` 已改名為 `Location`（代表機房內的組織分區，對應本案的 Row）。
為避免衝突，**併櫃單元在本規格命名為 `RackCluster`**（先前討論中的 RackPair / RackGroup 即此物）。
`member_count` 預設 `2`（雙併），但允許 N 併。

空間階層對齊 NetBox：

```
dcim.Site → dcim.Location(=Row) → RackCluster(本案新增) → dcim.Rack → dcim.Device
```

`RackCluster` 不取代 `Rack` 的歸屬，只是「物理併櫃 + 共用基礎設施」的疊加層。

---

## 1. 核心設計原則

1. **同網段 = 資料層不變量**：IP 永遠透過 `SubnetAffinityGroup (SAG)` 解析出唯一綁定的 `Prefix` 再配發，禁止落在綁定 Prefix 之外。人不需要靠紀律維持同網段。
2. **併櫃型式資料驅動**：所有共用基礎設施抽象成帶 `sharing_scope` 的 `Resource`。驗證引擎只認 scope，不寫死「單櫃 / 併櫃」分支。新增任何併櫃型式 = 新增一筆設定，零程式改動。
3. **兩個同網段平面分離**：
   - 管理平面（OOB/BMC）：scope 預設 `rack_cluster`（整組同網段），可覆寫為 `rack`。
   - 儲存資料平面：scope = `storage_domain`，可橫跨多個 RackCluster（storage 與其 initiator 需 L2 相鄰）。

---

## 2. 資料模型（plugin models）

詳細欄位見 `models.py`。摘要：

| Model | 角色 | 關鍵欄位 |
|---|---|---|
| `RackCluster` | 併櫃單元 / 故障域 | `member_count`, `coupling_profile`, `seismic_anchoring`, `combined_weight_limit_kg` |
| `RackClusterMembership` | Rack ↔ Cluster 綁定 | `rack(OneToOne)`, `cluster`, `cluster_role(A/B/...)` |
| `CouplingProfile` | 併櫃型式範本 | 各平面預設 scope（power/cooling/network/mgmt） |
| `Resource` | 共用基礎設施（CDU/busbar/PDU/ToR） | `resource_type`, `capacity`, `unit`, `redundancy_mode`, `redundancy_units`, `sharing_scope`, anchor(rack/cluster/location) |
| `DeviceDemand` | Device 對 Resource 的需求 | `device`, `resource`, `demand` |
| `SubnetAffinityGroup` | 同網段綁定群組 | `role(mgmt/storage/data)`, `scope`, anchor, `prefix(FK ipam.Prefix)` |
| `SAGMembership` | Device ↔ SAG | `device`, `sag` |
| `MoveIn` | 佈建交易 / 狀態機 | `device(OneToOne)`, `state`, `target_rack`, `requester` |
| `ResourceReservation` | 預留鎖（避免併櫃超賣） | `resource`, `movein`, `amount`, `scope_key` |

NetBox 原生重用（不重造）：`ipam.Prefix` / `ipam.IPAddress` / `ipam.VLAN`、`dcim.Rack` / `dcim.Device` / `dcim.Interface`。

---

## 3. 併櫃型式彈性面

`CouplingProfile` 提供預設；個別 `Resource` 仍可自帶 scope 覆寫 profile。各平面互相解耦——
可出現「電與冷共用、但管理網段各櫃獨立」這種混搭，引擎不需改。

| 維度 | 可選值 | 落點 |
|---|---|---|
| 供電 | `rack` / `rack_cluster` | power `Resource.sharing_scope` |
| 冷卻 | `rack` / `rack_cluster`（+ redundancy） | cooling `Resource.sharing_scope` + `redundancy_mode` |
| 網路 | `rack` / `rack_cluster` | network `Resource.sharing_scope` |
| 管理網段 | `rack` / `rack_cluster` | mgmt `SAG.scope` |
| 併櫃數 | `2` / `N` | `RackCluster.member_count` |

預設範本見 `coupling_profiles.yaml`（fully_shared / independent / shared_cooling_only / ai_liquid_pair）。

---

## 4. Move-in 狀態機

```
planned → reserved → racked → cabled → ip_allocated → commissioning → active
                ↘ (取消) planned          ↖ (驗證失敗) cabled
active → decommissioning → removed
```

各轉換的 guard：

| 轉換 | Guard（必須全過才放行） |
|---|---|
| `planned → reserved` | 用「申報值」跑容量驗證（U / 電 / 冷 / 承重 / IP 餘量）；通過則建立 `ResourceReservation`，鎖粒度 = 各 Resource 的 `sharing_scope` |
| `reserved → racked` | U 位置不衝突（front/rear、full/half depth） |
| `racked → cabled` | PDU 插座 / CDU 冷卻口 / 網路埠 足夠且未被佔用 |
| `cabled → ip_allocated` | **由 SAG 綁定 Prefix 配 IP；超出網段或 Prefix 耗盡即拒絕**（同網段不變量） |
| `ip_allocated → commissioning` | — |
| `commissioning → active` | 用「量測值」重跑容量驗證 + IP 連通性；任一失敗回退 `cabled` |
| `* → decommissioning → removed` | 釋放 U / 插座 / 冷卻口 / IP / 預留 |

---

## 5. 驗證規則（見 `validation.py`）

### 5.1 容量（scope 動態解析）

對 device 用到的每個 `Resource`：
1. 依 `Resource.sharing_scope` 蒐集該範圍內所有 device（rack / rack_cluster / row）。
2. `total = Σ 範圍內既有 demand + 本次新增 demand`。
3. `usable = capacity × redundancy_factor(redundancy_mode, redundancy_units)`
   - `N` → 1.0
   - `N+1` → `(k-1)/k`（k = `redundancy_units`，單一單元故障仍需扛全載）
   - `2N` → 0.5
4. `total > usable` → 拒絕 / 告警。

> 併櫃含義：共用 CDU 故障同時打掉整組，故 `ai_liquid_pair` 範本強制 cooling `redundancy_mode != N`（建議 lint 規則：cooling scope=rack_cluster 且 redundancy=N 時警告）。

### 5.2 同網段 IP 配發

```
sag    = resolve_sag(device, iface.role)     # role + scope → 唯一 SAG
prefix = sag.prefix
ip     = prefix.next_free(exclude=reserved)  # gateway/.1、broadcast、storage VIP 預留
assert ip in prefix                          # 不變量保護
if prefix.utilization >= 0.95: raise SubnetExhausted   # 95% 拒絕、80% 告警
```

storage array 注意預留「雙控制器 IP + 1 VIP」共三位址。

### 5.3 預留鎖（防併櫃超賣）

`ResourceReservation.scope_key` = `f"{resource.sharing_scope}:{anchor_id}"`。
同一 scope_key 下的所有 reservation 與既有 demand 一起計入 5.1 的 total，
確保 A 櫃與 B 櫃各自的 move-in 不會各自預留、加總後超賣共用 CDU/busbar。

---

## 6. 子網大小建議（IPAM 設定用）

| Scope | 建議遮罩 | 可用主機 | 適用 |
|---|---|---|---|
| 單櫃管理網（高密度） | /26 | 62 | 強隔離 |
| 單櫃管理網（一般） | /27 | 30 | 一般運算 |
| 併櫃管理網（雙併） | /26 | 62 | 涵蓋 A+B 兩櫃 mgmt |
| 整列共用管理網 | /24 | 254 | VLAN 數受限 |
| Storage 資料網 | /24+ | 視 initiator 數 | iSCSI/NVMe-oF，含所有掛載主機 |

---

## 7. 給 Claude Code 的實作指引

1. 以 NetBox plugin 形式建立 app（`netbox.models.NetBoxModel` 基底，自帶 change-logging / custom fields）。
2. 先落 `models.py`，跑 `makemigrations`；`RackClusterMembership` 用 `OneToOneField(dcim.Rack)`。
3. 把 5.1 / 5.2 / 5.3 實作在 `validation.py`，由 MoveIn 狀態轉換的 `clean()` / signal 呼叫。
4. 用 `coupling_profiles.yaml` 灌初始 `CouplingProfile` 與示範 `Resource`（fixtures / data migration）。
5. 前端沿用 IDCP 既有 React 元件：move-in wizard 對應狀態條，每步即時打驗證 API 回灰/紅/綠燈；
   rack 立面圖疊上 PDU 插座 / CDU 口佔用；RackCluster 視覺化把 A/B 兩櫃與共用 Resource 框在一起。
6. 加 lint：cooling scope=rack_cluster 且 redundancy=N → 警告（共用冷卻單點故障）。

---

## 檔案清單

- `README_SPEC.md` — 本文件（權威規格）
- `models.py` — Django / NetBox plugin model 骨架
- `validation.py` — 容量 + 同網段 IP + 預留鎖 驗證引擎
- `coupling_profiles.yaml` — 預設併櫃型式範本
