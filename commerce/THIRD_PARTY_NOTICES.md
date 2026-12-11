# Source adaptations

The global-intelligence land outline (`web/intel-land.txt`, inlined in `web/app.js`) is converted from
Natural Earth `ne_110m_land.geojson` (the `nvkelso/natural-earth-vector` repository).
Natural Earth publishes this data in the public domain:
https://www.naturalearthdata.com/about/terms-of-use/ . Made with Natural Earth.
World Monitor's public `GlobeMap` and `DeckGLMap` implementation informed the
persistent renderer lifecycle, camera transitions and GPU-layer architecture.
Its AGPL application code and branding are not bundled; the map adapter is an
independent implementation using the same public graphics stack.

The self-contained map package is pinned in `workbench/map/package-lock.json`:
globe.gl / Three.js (MIT), MapLibre GL JS (BSD-3-Clause), deck.gl (MIT), and
world-atlas / topojson-client / d3-geo (ISC). Full notices for the actual bundle
and worker are retained in [workbench/map/THIRD_PARTY_LICENSES.txt](workbench/map/THIRD_PARTY_LICENSES.txt).
The local earth-day texture is from the MIT `three-globe` npm package's
`example/img/earth-day.jpg` (NASA Blue Marble). Country geometry is the
world-atlas Natural Earth 110m dataset (public domain). These are static
reference assets, not live imagery. Chinese names use the existing CLDR-based
catalogue and the local adapter's abbreviated-name mappings. Borders follow
Natural Earth and do not assert a political boundary policy.

The following MIT-licensed projects informed this implementation. Full license
texts are retained alongside this notice. No account data, credentials, current
marketplace tariffs or storefront assets were imported by those earlier adaptations.

| Source snapshot | Adapted material | Local implementation |
| --- | --- | --- |
| [ozon-ops @ 2121d98d9c34b62dc6580adf93f0e7943e29832e](https://github.com/tiantangcao1980-web/ozon-ops/tree/2121d98d9c34b62dc6580adf93f0e7943e29832e) | Cost decomposition and missing-data states from `src/rules/economics.mjs`, `src/ops/margin.mjs`; stock-cover and pack rounding from `src/ops/restock.mjs` | `operations_analysis.py` and synthetic acceptance tests |
| [kjds @ 806fe6887dceec47501a3d36925ef27cead53eb2](https://github.com/tiantangcao1980-web/kjds/tree/806fe6887dceec47501a3d36925ef27cead53eb2) | CJK query terms, bilingual synonyms, capped occurrences, IDF and concept coverage from `plugin-src/lib/text.js`, `plugin-src/lib/search.js`; priority vocabulary from `ops-core/src/alerts.mjs` | `knowledge_ranking.py` and draft restock priorities |

The adapted Python code changes source behavior: no implicit zero costs or
marketplace fee tables; no fixed 30-day divisor; no early velocity rounding;
missing or unobserved demand does not become a zero purchase recommendation.
Synonym variants are scored as alternatives within a concept, and authorized
note scope remains enforced by the existing service.

## ozon-ops license

MIT License

Copyright (c) 2026 tiantangcao1980-web and ozon-ops contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.

## kjds license

MIT License

Copyright (c) 2026 KJDS contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.


## React 工作台

`commerce/workbench/package-lock.json` 固定本地构建依赖：React / React DOM（MIT）及运行时依赖 `scheduler`（MIT）。运行页面不从 CDN 加载依赖，原 CopilotKit / AG-UI / A2UI / Zod / RxJS 依赖已在阶段 2 移除。打包产物保留上游法律注释；许可证以各固定依赖包为准。

实际进入工作台 bundle 的依赖许可证原文保留在 [workbench/licenses/THIRD_PARTY_LICENSES.txt](workbench/licenses/THIRD_PARTY_LICENSES.txt)。

若 `commerce/workbench/package-lock.json` 中存在未声明 SPDX 许可的条目，必须在 [依赖许可证据](workbench/licenses/DEPENDENCY_LICENSES.json) 中按包名和版本登记并校验安装包原文 SHA-256；当前精简后全部锁定依赖均自带标准 SPDX 许可。该记录不代表法律审阅通过，也不能替代项目自身许可证。


## Personal Agent OS capability reference

The review sample/deduplication and geometric packing capabilities were studied
from Personal Agent OS (`services/api/commerce_reviews.py` and
`services/api/commerce_growth.py`). The local review summarizer and packing
estimator are independent implementations using the Python standard library.
No source project's runtime data, assets, framework or dependencies are bundled.
This reference does not assert an upstream license or confer distribution rights
for that separate project. Adoption scope is recorded in SOURCE-INTEGRATION.md.


The second capability batch also references Personal Agent OS
`commerce_imports.py`, `workflow_contract.py`, `knowledge_service.py` and
`memory_governance_service.py` for staged imports, graph validation and
source-bound knowledge invalidation. Local implementations reuse phone-lab's
existing task, draft and evidence stores. No upstream graph framework, account
store, runtime database or bundled dependency was copied.

The third capability batch (2026-11-18) references Personal Agent OS
`commerce_selection.py`, `commerce_demand.py`, `commerce_competitors.py`,
`commerce_fulfillment.py` and the experiment section of `commerce_actions.py`
for the selection scorecard, demand-trend corroboration, snapshot comparison,
shipment variance and single-variable experiment checks. `decision_checks.py`
is an independent standard-library implementation; no upstream code, framework,
runtime data or dependency was copied.

The 2026-11-18 review of external agent-platform repositories studied mechanisms
only. `phone_screen.py` (Android accessibility text and tap-by-text, after
OpenMausBot `server/drivers/phone-proxy.ts`, Apache-2.0) was implemented
independently in this project. No upstream source code, prompt text, data
structure or asset was copied. No upstream license or distribution right is
asserted for those separate projects.

## Optional scrcpy-server runtime

The experimental low-latency phone preview can launch the unmodified
`scrcpy-server` v5.0.1 from Genymobile/scrcpy (Apache License 2.0,
https://github.com/Genymobile/scrcpy). The jar is not bundled or committed; it
lives in the private `.local/` directory and is supplied by the operator. The
protocol implementation in `commerce/phone_scrcpy.py` is original; no scrcpy
source is copied into this repository. A distribution that bundles the jar must
include the Apache License 2.0 text and the upstream NOTICE.
