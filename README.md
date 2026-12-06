# 31-corkfloat · 软木塞浮选分选台

**所属领域**：其它垂类  
**子方向**：软木·密度浮选封存与成品垛发出

## 主链路

冲坯批次登记 → 密度浮选封存 → 孔径/外观检选 → 蒸煮消毒结批 → 成品垛位 → 出库扣垛粒数

## 技术栈

- FastAPI + Vue 3（CDN）+ SQLite
- 环境变量 `CORKFLOAT_DB`（默认 `data/corkfloat.db`，容器内 `/data/corkfloat.db`）
- 本机端口 **13540**

## 账号

| 账号 | 口令 | 角色 |
| --- | --- | --- |
| corker | float-demo | 可写 |
| viewer | float-demo | 只读 |

## 一键起栈（交付）

```bash
cd projects/31-corkfloat
docker compose up -d --build
```

浏览器访问：http://127.0.0.1:13523/

## 开发 / 冒烟

```bash
pip install -r requirements.txt
set CORKFLOAT_DB=data/corkfloat.db
pytest
uvicorn app:app --host 127.0.0.1 --port 13540
```

## 骨架一句话（出题用）

浮选密度封存与孔径检选升正、消毒结批与出库扣垛之间的不变量，可迫模型在「整批事务封存」与「分段影子封存」等写路径上择一。

## 空桩

- `backend/density_stub.py` — 外置密度计
- `backend/optic_stub.py` — 孔径光学仪

## corkfloat-13 · 双路抢蒸煮釜占用（收口）

跨班交接耳机里两路同时喊「占了三号釜」、屏上出现两枚占用。本编号只保留**一种裁决：草案派**——

1. 两路先写并行意向（`kettle_occupations.state='意向'`），各持全局唯一釜占用令牌 `token` 与釜内单调序号；
2. 锁争用服务 `backend/mutex.py` 的 `grab_record` 只做抢占登记（`flow_lock_grabs`），**占锁双成功**、各发 `lock_token`——釜占锁只管抢占，不裁决正式占用；`acquire` 则升级为条件 UPSERT + 租约的排他临界锁，供确认/开表/认领串行化；
3. 胜方点确认（`kettle_token_flow.confirm_intention`）在「排他确认锁 + `BEGIN IMMEDIATE`」事务内落下**唯一一记正式占用戳**（`state='正式'`，部分唯一索引 `ux_kettle_formal_once` 硬保证同釜至多一枚）；败方意向置「作废」、行保留在正式占用台账，并写 `kettle_contention_traces` 争用痕；
4. 计时协同 `backend/kettle_timer_flow.py` 只认胜方正式戳，败方令牌不能开表；阀位服务 `backend/kettle_valve_flow.py` 的「已占」只推导自唯一正式戳；三类假象（双占 / 计时可开 / 阀位已占）各有 `*_mirage` 检测与红测。

页面顺序：占用页 `frontend/js/views/kettle_desk.js`（导航「釜占用」）→ 蒸煮页 `steam_desk.js` 新增釜占用面板，败方行以 `kettle-row--loser-occupied` 涂成「已占·争用败」→ 阀位页 `valve_desk.js`（导航「阀位」）→ 总览页新增釜占用/争用统计 → 登录页沿用。

测试与复演：

```bash
pytest tests/cf_f13_kettle_token.py tests/cf_f13_mirage_kettle.py tests/cf_f13_race_kettle.py -v
python scripts/race_cf_f13_kettle.py --rounds 10
```

- `tests/cf_f13_kettle_token.py`：令牌唯一/序号、唯一正式戳、败方行仍在台账、双正式索引判失败、占锁双成功、API 全链路与鉴权；
- `tests/cf_f13_mirage_kettle.py`：双占假象、计时可开假象、阀位已占假象各自红测 + 五页顺序源码/视图断言（含「蒸煮页把败方涂成已占」）；
- `tests/cf_f13_race_kettle.py`：中文夹具 `双路同釜双占` 与并发主测 `test_race_cf_f13_kettle`（真实线程 + Barrier + 独立连接）及多轮重复。

库路径不迁：仍走 `CORKFLOAT_DB` / `backend.db` 引导，新表随 `SCHEMA` 与 `fixtures/seed.json` 的 `steam_kettles`（K-01 一号釜 / K-02 二号釜 / K-03 三号釜）幂等落地。
