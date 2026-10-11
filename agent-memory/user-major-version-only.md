---
name: user-major-version-only
description: 用户的版本控制哲学：只认大版本、无小版本、版本更迭由用户拍板
metadata:
  node_type: memory
  type: feedback
  originSessionId: sess_c8f66511-f092-4b3e-881b-baa4b990694c
---

用户明确要求（2026-10-05）：**只认大版本制**。同一个大版本内部（哪怕上百轮迭代）不记录任何小版本/批次号（V1 先例：迭代上百轮从无 V1.1）；大版本的设立与更迭（V1→V2→V3）**只能由用户明确宣布**，执行方不得自行判定或自行打版本号。

**Why:** 用户不关心中间态管理，只要"当前能用的大版本 + 随时可回的上一版快照"；例行快照/小版本号对他是噪音。

**How to apply:** 不逐批快照、不打 V2.N 之类的号；开发期间若某批风险大可做无名临时备份（用完即删，不构成版本）；只有用户说"定稿 V2/出 V3"时才做同款双保险封存（源码版+绿色版 zip）。APP_VERSION 常量只在用户宣布大版本更迭时更新。相关：[[scientific-figure-extractor-project]]
