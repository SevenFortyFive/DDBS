# 分布式图片向量数据库的逻辑结构

项目通过一个协调节点提供 Web 界面和 HTTP API，由多个存储节点保存图片、拍摄信息和特征向量。浏览和检索先确定访问哪些分片，再交给节点执行，最后由协调节点合并结果。

## 进程与存储边界

```mermaid
flowchart TB
    Browser[浏览器] -->|静态资源和 API| Coordinator[协调节点]
    Coordinator -->|模式、路由和统计| Catalog[catalog.sqlite]
    Coordinator -->|内部 HTTP| Storage[存储节点 1 至 3]
    Storage -->|各自读写| NodeDB[每节点独立的 SQLite 文件]
```

| 组件 | 默认地址或文件 | 职责 |
| --- | --- | --- |
| 协调进程 | `127.0.0.1:8760` | 提供网页和公开 API，校验请求，提取向量，规划分片，调度节点并合并结果。 |
| 协调目录库 | `.data/hybrid/catalog.sqlite` | 保存全局关系、分片规则、逻辑分片、节点及其分配、数据集路由、查询统计和节点快照。 |
| 三个存储进程 | `127.0.0.1:8761` 至 `127.0.0.1:8763` | 提供内部 API，分别执行本地读写、筛选和向量评分。 |
| 三个存储库 | `.data/hybrid/node-1.sqlite` 至 `node-3.sqlite` | 每个节点保存自己分片上的图片记录、原图、缩略图、拍摄信息和向量。每张图片的相关行都在同一节点。 |

[`run.py launch`](../run.py) 启动四个进程，等待所有节点的数据库达到当前版本，再按启动参数导入示例。默认数据库根目录为 `.data/<strategy>/`，可用 `--data-dir` 指定。单独运行 `node` 和 `coordinator` 时可指定各自的地址和数据库文件，协调节点按传入顺序为 1–8 个节点编号。每个分片归属一个节点，当前实现采用单副本。SQLite 事务和读快照都以单个数据库文件为边界。

## 代码组织

| 路径 | 作用 |
| --- | --- |
| [`run.py`](../run.py)、[`start.cmd`](../start.cmd)、[`stop.cmd`](../stop.cmd) | 启停进程。Windows 启动脚本负责准备 `database-hw` 环境并打开网页。 |
| [`web/index.html`](../web/index.html)、[`web/app.js`](../web/app.js)、[`web/style.css`](../web/style.css) | 网页入口、模块入口和样式。 |
| [`web/js/`](../web/js/) | `main.js` 负责角色切换、页面路由、事件绑定与刷新。`search.js`、`records.js`、`importer.js`、`cluster.js` 分别负责检索、图库、导入和节点状态。`cluster-catalog.js` 渲染管理目录和统计。`capture.js` 负责拍摄信息的表单及筛选，`api.js` 负责 API 调用，`state.js` 和 `events.js` 提供共享状态和事件，`dom.js` 和 `labels.js` 提供界面辅助函数、页面文案及标签。 |
| [`vector_db/network/`](../vector_db/network/) | `api.py` 将协调入口和节点内部 API 映射到业务方法并按角色投影结果，`access.py` 管理管理员会话与内部凭证，`transport.py` 负责 HTTP 和 JSON 传输，`node_client.py` 调用节点并收集耗时及错误。 |
| [`vector_db/cluster/`](../vector_db/cluster/) | `coordinator.py` 编排导入、读写和查询，`catalog.py` 管理全局模式、分片、分配、路由及持久化统计，`validation.py` 校验图片、分页、筛选条件等输入。 |
| [`vector_db/storage/`](../vector_db/storage/) | `node.py` 执行节点本地操作，`connection.py` 管理 SQLite 连接和事务，`schema.py` 负责建表、迁移和读取实际模式，`queries.py` 构建筛选 SQL，`writes.py` 提供行级写入函数，`backfill.py` 补算缺失的 ResNet 向量。 |
| [`vector_db/images/`](../vector_db/images/) | `features.py` 管理解码、向量归一化和模型版本，`visual_features.py` 实现经典描述符，`resnet.py` 加载并运行预训练模型。`capture.py` 处理 EXIF，`demo.py` 管理示例。 |
| [`vector_db/ranking.py`](../vector_db/ranking.py)、[`vector_db/errors.py`](../vector_db/errors.py) | 节点和协调进程共用的评分排序规则、统一的业务错误类型。 |
| [`demo_photos/`](../demo_photos/)、[`tests/`](../tests/)、[`benchmark_vectors.py`](../benchmark_vectors.py) | 实拍案例及来源清单、业务与迁移测试、向量检索对照实验。 |

## 全局外模式与用户视图

协调节点在分布式图库上提供两个全局外模式。两种视图使用同一套跨节点路由和查询逻辑，由协调节点决定可执行的操作及返回的字段。

| 视图 | 可读取的内容 | 可执行的管理操作 |
| --- | --- | --- |
| 普通用户视图 | 数据集与模型选项、图片编号、原图、缩略图、分类、标签、拍摄信息、所选模型的向量和检索相似度。 | 无。提交查询图或向量只产生一次检索。 |
| 管理员视图 | 普通用户可读取的内容，以及图片所在节点和分片、数据库文件名、修订历史、向量覆盖率、执行轨迹和协调目录元数据。 | 导入图片和示例，修改元数据或向量，替换原图，删除记录，切换查询调度方式。 |

管理员登录后，协调节点使用进程内会话记录和 `HttpOnly` Cookie 识别身份。浏览器以外的启动程序使用内部凭证检查节点状态和导入示例。存储节点对所有内部请求校验该凭证。浏览器对管理接口缺少有效会话时收到 HTTP 403。外模式通过 API 的字段投影实现，适用于协调节点汇总的跨分片结果。

## 分布式多级模式

| 层级 | 本项目中的实现 |
| --- | --- |
| 全局外模式 | 普通用户与管理员的 API 字段投影和页面。 |
| 全局概念模式 | `global_schemas` 描述跨节点的逻辑关系、属性和主键。全局图片主键使用同一套图片编号，分类和设备等节点本地字典通过名称或描述字段投影到全局关系。 |
| 分片模式 | `fragmentation_rules` 描述 `images` 根关系的水平分片策略，`fragments` 登记逻辑分片。文件、向量和拍摄信息等子记录按图片归属存放。 |
| 分配模式 | `fragment_allocations` 将逻辑分片对应到 `database_nodes` 中的一个存储节点。`placements` 和 `dataset_routes` 分别补充按数据集写入和查询的路由。 |
| 局部概念模式 | 每个节点独立维护图片、文件、向量及字典等 11 张 SQLite 表，局部字典通过整数主键关联。 |
| 局部内模式 | 每个节点独立的 SQLite 文件、B-tree 索引及 WAL，向量以小端 `float32` BLOB 保存。 |

`global_schemas` 保存的是关系定义。实际图片和向量由节点保存，协调节点通过路由、节点查询和结果归并形成跨分片视图。`query_statistics` 和 `node_statistics` 提供运行时观测。

管理员的「节点与分片」展示六个层级。全局外模式列出两种角色可见的数据和可执行的操作。全局概念、分片及分配模式来自协调目录库。局部概念与局部内模式来自当前选定的存储节点。节点在同一读事务中从 `sqlite_schema`、`pragma_table_info`、`pragma_foreign_key_list` 和索引 PRAGMA 获取模式定义，页面按选定关系展示字段、主键顺序、外键及索引。存储参数读取该节点的 `user_version`、`journal_mode` 与 `page_size`，向量格式按应用实际编码展示。切换关系使用已加载的节点定义。

## 请求与数据流

| 公开 API | 协调节点与存储节点的分工 |
| --- | --- |
| `GET /api/session`、`POST /api/session`、`DELETE /api/session` | 读取当前角色、用管理员密码创建会话并设置 Cookie、注销会话并清除 Cookie。 |
| `GET /api/library` | 返回数据集名称和可选特征模型，由协调节点读取目录库和模型配置。 |
| `POST /api/images/import` | 每批处理 1–20 张图片，支持批次级或单图级 `tags` 数组。协调节点逐张验证、提取 EXIF、生成缩略图和已启用模型的向量，登记路由后调用 `POST /internal/records`。节点在同一事务中写入图片、标签和首条修订，接口逐张报告成功、重复或失败。 |
| `GET /api/images` | 协调节点按数据集确定目标分片，通过 `POST /internal/list` 下发过滤条件和 `after` 游标。各节点按图片编号返回一页候选和匹配总数，协调节点合并排序并生成下一页游标。 |
| `POST /api/search` | 接收查询图片或向量，以及可选的模型、筛选条件和 Top-K。协调节点生成或归一化查询向量，并行或串行调用 `POST /internal/search`。节点先用 SQL 筛选，再扫描指定模型和维度的向量，按余弦相似度取局部 Top-K。协调节点合并后返回全局 Top-K 和执行详情。分数相同时先比较图片编号中的记录键，再比较完整编号。 |
| `GET /api/images/{id}` | 从编号解析分片，定位唯一节点并读取记录和指定模型的向量，实拍案例可附带来源信息。管理员响应另包含存储位置与最近 20 条 `history`。 |
| `GET /api/images/{id}/content`、`GET /api/images/{id}/thumbnail` | 从所属节点读取原图或缩略图的二进制数据。缩略图缺失时返回原图。 |
| `PATCH /api/images/{id}`、`DELETE /api/images/{id}` | 编辑可修改元数据、标签、拍摄信息、原图或单个模型向量。`tags: []` 清空标签。替换原图会重建文件信息、向量和 EXIF 基础字段。版本冲突返回 HTTP 409，成功编辑和修订行在同一事务内提交。删除图片时外键级联清理相关子行。 |
| `GET /api/nodes` | 探测存储节点并写入健康状态和最新成功快照。返回路由、节点状态、记录数和各模型覆盖率。`dataset_inventory` 提供登记时间及写入分片，`datasets` 表示已登记查询分片，`resnet_enabled` 表示协调节点能否提取 ResNet 向量。`metadata` 返回七张元数据表的管理视图，其中查询统计按窗口聚合。 |
| `GET /api/nodes/{id}/schema` | 通过带凭证的 `GET /internal/schema` 读取指定节点的 SQLite 元数据。返回节点编号、数据库文件名、版本、日志模式、页大小及 `tables`，其中每张表含 `columns`、`foreign_keys` 和 `indexes`。未登记节点返回 HTTP 404，节点无法访问或响应编号不符时返回 HTTP 503。 |
| `POST /api/demo`、`POST /api/demo/photos`、`GET /api/demo/photos` | 导入合成示例、导入实拍参考图或读取实拍案例清单。导入使用同一套图片写入流程。 |

`GET /api/nodes`、节点模式查询、图片导入与修改或删除、示例导入均须管理员授权。浏览和检索对两种角色开放。管理员响应附带 `trace`，普通用户查询采用并行调度并返回图库投影。

成功完成的图库浏览、以图搜图和向量检索均由协调节点按 UTC 分钟、查询类型和调度方式聚合。耗时包含协调节点内部的验证、向量准备、路由、节点调用和归并，计时在统计写盘与对浏览器编码响应前结束。通信量使用协调节点与存储节点实际收发的 HTTP 正文长度，单位为字节。零目标节点的查询仍计一次。管理页展示含当前分钟在内的最近 60 个分钟桶，每分钟频率为总次数除以 60。成功写入时清理 24 小时窗口之前的桶。

访问节点状态时进行采样。节点负载取当前执行中的内部浏览和检索数，另显示该节点进程已处理的查询累计数。容量取 SQLite 页数乘页大小以及数据库所在卷的可用空间。数据库页占用对应 SQLite 数据库内容，WAL 和共享内存文件的物理占用另计。离线时更新检查状态并保留最近的成功样本，样本时间与状态检查时间分别记录。

导入时，数据集名和 UUID `request_id` 生成确定性的记录键，图片编号采用 `s<分片号>-<记录键>`。缺少请求编号时，协调节点生成一个 UUID。同一数据集重用相同的 `request_id` 时，节点会返回同编号的已有记录。改变图片的数据集归属时，协调节点先为新数据集登记原分片，再更新节点里的 `images.dataset_id`。图片编号、逻辑分片和所属节点由此保持稳定。写入失败或删除后，目录库可以保留先前登记的路由，节点端的筛选仍按图片当前的数据集字段执行。

API 的默认模型为 `spatial-texture-v2`（386 维），经典旧模型为 `color-spatial-gradient-v1`（208 维）。启用 ResNet 后，网页优先选择 `resnet18-imagenet1k-v1`（512 维），仍可切换经典模型。显式的图片模型请求需要协调节点具备对应的提取能力，原始向量请求按模型和维度匹配已存向量。节点按批读取匹配向量并精确评分，评分和候选摘要读取共用同一节点的读事务。跨节点检索、浏览没有全局快照。

### ResNet 推理与向量补算

`run.py launch --resnet` 先运行 `index-resnet`，从本地节点库存储的原图补算缺失向量，再启动四个进程。`storage/backfill.py` 在写事务外完成推理，写入前核对原图 SHA-256 及向量是否仍缺失。重复运行跳过已有模型行，图片元数据与修订号保持原值。

在线推理由协调进程完成，存储进程只接收向量及写入参数。协调进程将完成 EXIF 旋转的 RGB 图交给 TorchVision 预训练权重自带的预处理，在 PyTorch CPU 推理模式中读取 ResNet-18 全局平均池化后的 512 维输出，再做 L2 归一化。各模型以名称区分，继续存入 `image_embeddings`，因此沿用节点数据库版本 4。经典模式替换原图时也会清理已失效的旧 ResNet 向量，下次启用 ResNet 可以重新补算。

## 分片策略

| 策略 | 新记录分配 | 带数据集条件的查询 |
| --- | --- | --- |
| `hash` | 每个节点固定一个逻辑分片，按记录键的哈希在所有分片中选择。 | 广播给全部节点，由节点按数据集筛选。 |
| `dataset` | 数据集首次导入时，在已有逻辑分片数最少的节点上创建一个写入分片。 | 访问 `dataset_routes` 记录的分片。若有其他分片上的记录改入该数据集，查询会访问新增的路由分片。 |
| `hybrid` | 首次导入按请求分片数选择若干节点，每节点创建一个写入分片，再按记录键哈希选分片。后续导入沿用已有分配。 | 访问 `dataset_routes` 记录的分片。首次规划的写入分片由实际登记路由的写入或改归属操作逐步纳入查询。 |

规则中的 `record_key` 是图片全局编号里去掉分片前缀的记录键。各分片携带根关系中的图片及其关联数据。

全库查询访问全部节点。`placements` 决定新记录写到哪里，`dataset_routes` 决定查询访问哪里。它们以同一组字段标识数据集与分片，但有各自独立的用途。

## 数据库 E-R 图

[可编辑 Draw.io 图集](database-design.drawio) 包含全局概念 E-R 图、协调目录库 E-R 图、单个存储节点 E-R 图和分片分配与查询路由图。表图显示主要字段和键，完整字段见下文。

### 协调目录库与跨库关系

```mermaid
erDiagram
    direction TB
    CONFIG {
        TEXT key PK
        TEXT value
    }
    GLOBAL_SCHEMAS {
        TEXT relation_name PK
        TEXT columns_json
        TEXT primary_key_json
    }
    FRAGMENTATION_RULES {
        TEXT strategy PK
        TEXT relation_name FK
        TEXT keys_json
    }
    DATABASE_NODES {
        INTEGER id PK
        TEXT address
        TEXT status
    }
    DATASETS {
        TEXT name PK
        TEXT created_at
    }
    FRAGMENTS {
        INTEGER id PK
        TEXT strategy FK
    }
    FRAGMENT_ALLOCATIONS {
        INTEGER fragment_id PK, FK
        INTEGER node_id FK
    }
    NODE_STATISTICS {
        INTEGER node_id PK, FK
        REAL sampled_at
    }
    QUERY_STATISTICS {
        INTEGER minute PK
        TEXT operation PK
        TEXT execution PK
        INTEGER query_count
    }
    PLACEMENTS {
        TEXT dataset PK, FK
        INTEGER shard PK, FK
    }
    DATASET_ROUTES {
        TEXT dataset PK, FK
        INTEGER shard PK, FK
    }
    IMAGES {
        INTEGER shard
    }
    GLOBAL_SCHEMAS ||..o{ FRAGMENTATION_RULES : "定义规则"
    FRAGMENTATION_RULES ||..o{ FRAGMENTS : "形成分片"
    FRAGMENTS ||--|| FRAGMENT_ALLOCATIONS : "登记分配"
    DATABASE_NODES ||..o{ FRAGMENT_ALLOCATIONS : "承载分片"
    DATABASE_NODES ||--o| NODE_STATISTICS : "保存最近样本"
    DATASETS ||--o{ PLACEMENTS : "分配写入"
    DATASETS ||--o{ DATASET_ROUTES : "登记查询"
    FRAGMENTS ||--o{ PLACEMENTS : "写入分配"
    FRAGMENTS ||--o{ DATASET_ROUTES : "查询路由"
    FRAGMENTS ||..o{ IMAGES : "跨库分片归属"
```

协调库内依赖由 SQLite 外键声明，应用在同一事务中创建每个逻辑分片与其唯一分配。`database_nodes.id` 对应进程启动配置中的编号。`images` 位于独立存储库，其 `shard` 与目录库的 `fragments.id` 由应用跨库关联。目录库和存储库通过数据集名称交换请求，存储库内部整型字典 ID 仅在各自数据库内有效。

### 单个存储库

```mermaid
erDiagram
    direction TB
    IMAGES {
        TEXT id PK
        INTEGER shard
        INTEGER dataset_id FK
        INTEGER category_id FK
    }
    DATASETS {
        INTEGER id PK
        TEXT name UK
    }
    CATEGORIES {
        INTEGER id PK
        TEXT name UK
    }
    IMAGE_FILES {
        TEXT image_id PK, FK
    }
    IMAGE_CAPTURE {
        TEXT image_id PK, FK
        INTEGER camera_id FK
        INTEGER lens_id FK
    }
    IMAGE_EMBEDDINGS {
        TEXT image_id PK, FK
        TEXT model PK
    }
    CAMERAS {
        INTEGER id PK
    }
    LENSES {
        INTEGER id PK
    }
    DATASETS ||..o{ IMAGES : "收录"
    CATEGORIES ||..o{ IMAGES : "归类"
    IMAGES ||--o| IMAGE_FILES : "包含文件"
    IMAGES ||--o| IMAGE_CAPTURE : "包含拍摄记录"
    IMAGES ||--o{ IMAGE_EMBEDDINGS : "包含模型向量"
    CAMERAS |o..o{ IMAGE_CAPTURE : "相机"
    LENSES |o..o{ IMAGE_CAPTURE : "镜头"
```

```mermaid
erDiagram
    direction TB
    IMAGES {
        TEXT id PK
        INTEGER revision
    }
    TAGS {
        INTEGER id PK
        TEXT name UK
    }
    IMAGE_TAGS {
        TEXT image_id PK, FK
        INTEGER tag_id PK, FK
    }
    IMAGE_REVISIONS {
        TEXT image_id PK, FK
        INTEGER revision PK
        TEXT action
    }
    IMAGES ||--o{ IMAGE_TAGS : "使用标签"
    TAGS ||--o{ IMAGE_TAGS : "附着"
    IMAGES ||--o{ IMAGE_REVISIONS : "记录修订"
```

图按 SQLite 约束展示基数。`image_files` 和 `image_capture` 的主键兼外键，保证每张图片至多有一行对应记录。应用在导入或拆表迁移时为每张图片写入这两行，即使没有 EXIF 也会生成 `source = 'none'` 的拍摄记录。图片删除触发 `image_files`、`image_capture`、`image_embeddings` 级联删除。相机和镜头可由多条拍摄记录共享，也可没有引用，删除图片时设备字典行保留。

## 数据表和字段

`PK` 表示主键，`FK` 表示 SQLite 声明的外键。复合主键以完整字段组保证唯一。下表中的可空性和约束以建表 SQL 为准。

### 协调目录库的 11 张表

DDL 位于 [`vector_db/cluster/catalog.py`](../vector_db/cluster/catalog.py)。

| 表 | 字段 | SQLite 类型 | 约束与含义 |
| --- | --- | --- | --- |
| `config` | `key` | `TEXT` | PK。应用写入 `strategy`、`node_count` 两个配置键。 |
| `config` | `value` | `TEXT` | 非空。策略名或字符串形式的节点数，启动时检查配置是否与已有目录兼容。 |
| `global_schemas` | `relation_name` | `TEXT` | 非空 PK。跨节点逻辑关系名称。 |
| `global_schemas` | `columns_json`、`primary_key_json` | `TEXT` | 非空有效 JSON。按顺序保存字段名和主键字段名。 |
| `global_schemas` | `description` | `TEXT` | 非空。逻辑关系及其引用说明。 |
| `fragmentation_rules` | `strategy` | `TEXT` | 非空 PK。取值 `hybrid`、`hash` 或 `dataset`。当前策略由 `config` 指定。 |
| `fragmentation_rules` | `relation_name` | `TEXT` | 非空，FK → `global_schemas.relation_name`。三个策略均对 `images` 根关系分片。 |
| `fragmentation_rules` | `fragment_type`、`keys_json`、`rule` | `TEXT` | 非空。分片类型、分片键的有效 JSON 和路由规则说明。 |
| `fragments` | `id` | `INTEGER` | PK，值大于 0。逻辑分片编号。 |
| `fragments` | `strategy` | `TEXT` | 非空，FK → `fragmentation_rules.strategy`。创建该分片的策略。 |
| `database_nodes` | `id`、`address` | `INTEGER`、`TEXT` | 节点编号是大于 0 的 PK，地址来自启动配置，允许为空。 |
| `database_nodes` | `status` | `TEXT` | 非空。取值为 `unknown`、`online` 或 `offline`，初始为 `unknown`。 |
| `database_nodes` | `last_checked_at`、`last_error` | `REAL`、`TEXT` | 可空。最近检查的 Unix 时间戳（秒）与当次失败详情。 |
| `fragment_allocations` | `fragment_id`、`node_id` | `INTEGER` | `fragment_id` 是 PK 和 FK → `fragments.id`，确保单分片只有一个节点。`node_id` 非空，FK → `database_nodes.id`。 |
| `datasets` | `name` | `TEXT` | 非空 PK。目录库中用于分片规划和查询路由的名称。 |
| `datasets` | `created_at` | `TEXT` | 可空。首次登记的 UTC 时间，旧目录迁入的数据集没有原登记时间。 |
| `placements` | `dataset` | `TEXT` | 非空，PK 的一部分，FK → `datasets.name`。`hash` 模式直接使用所有固定分片。 |
| `placements` | `shard` | `INTEGER` | 非空，PK 的一部分，FK → `fragments.id`。 |
| `dataset_routes` | `dataset` | `TEXT` | 非空，PK 的一部分，FK → `datasets.name`。 |
| `dataset_routes` | `shard` | `INTEGER` | 非空，PK 的一部分，FK → `fragments.id`，覆盖导入和改归属后应访问的分片。 |
| `query_statistics` | `minute`、`operation`、`execution` | `INTEGER`、`TEXT`、`TEXT` | 非空，复合 PK。`minute` 为 Unix 秒时间戳整除 60，查询类型为 `browse`、`search_image` 或 `search_vector`，调度方式为 `parallel` 或 `serial`。 |
| `query_statistics` | `query_count`、`node_requests` | `INTEGER` | 非空。成功查询次数和对应的节点 RPC 次数。 |
| `query_statistics` | `total_ms`、`max_ms` | `REAL` | 非空。桶内查询耗时总和和最大值，单位毫秒。 |
| `query_statistics` | `request_bytes`、`response_bytes` | `INTEGER` | 非空。桶内向节点下发和由节点回传的 HTTP 正文总字节数。 |
| `node_statistics` | `node_id`、`sampled_at` | `INTEGER`、`REAL` | 节点编号是 PK 和 FK → `database_nodes.id`。采样 UNIX 时间戳以秒为单位，非空。 |
| `node_statistics` | `records`、`image_bytes` | `INTEGER` | 非空。图片记录总数和原图总字节数。 |
| `node_statistics` | `active_queries`、`completed_queries` | `INTEGER` | 可空。节点采样时的在途查询数，以及当前进程自启动以来处理完的内部浏览和检索请求数。 |
| `node_statistics` | `database_bytes`、`disk_free_bytes` | `INTEGER` | 可空。SQLite 页占用和数据库所在卷可用空间，单位字节。 |

### 存储节点的 11 张表

DDL 与迁移位于 [`vector_db/storage/schema.py`](../vector_db/storage/schema.py)。三个存储库采用同一套 schema。每张表的用途和约束如下。

#### `images` 图片主记录

| 字段 | SQLite 类型 | 约束与含义 |
| --- | --- | --- |
| `id` | `TEXT` | 非空 PK。包含逻辑分片与记录键的图片编号。 |
| `shard` | `INTEGER` | 非空，值大于 0。逻辑关联协调目录库的 `fragments.id`。 |
| `filename` | `TEXT` | 非空。显示和搜索用的文件名。 |
| `category_id` | `INTEGER` | 非空，FK → 本库 `categories.id`。 |
| `dataset_id` | `INTEGER` | 非空，FK → 本库 `datasets.id`。 |
| `created_at` | `TEXT` | 非空。创建时间，正常写入使用 ISO 8601 UTC 时间戳。 |
| `updated_at` | `TEXT` | 非空。最近一次图片记录写入时间，正常写入使用 ISO 8601 UTC 时间戳。 |
| `revision` | `INTEGER` | 非空，默认 1，值大于 0。用于乐观并发校验。 |

#### `image_files` 文件内容与属性

| 字段 | SQLite 类型 | 约束与含义 |
| --- | --- | --- |
| `image_id` | `TEXT` | 非空 PK，FK → `images.id`，级联删除。 |
| `mime` | `TEXT` | 非空。原图的 MIME 类型，当前导入支持 JPEG、PNG 和 WebP。 |
| `size` | `INTEGER` | 非空。原图字节数，大于 0，必须等于 `length(content)`。 |
| `width` | `INTEGER` | 可空，有值时大于 0。图片宽度，单位为像素。 |
| `height` | `INTEGER` | 可空，有值时大于 0。图片高度，单位为像素。 |
| `sha256` | `TEXT` | 非空，长度为 64。原图的 SHA-256 十六进制摘要，字段没有唯一约束。 |
| `content` | `BLOB` | 非空。上传的原图字节。 |
| `thumbnail` | `BLOB` | 可空。生成的 JPEG 缩略图字节。 |

#### `image_capture` 拍摄信息

| 字段 | SQLite 类型 | 约束与含义 |
| --- | --- | --- |
| `image_id` | `TEXT` | 非空 PK，FK → `images.id`，级联删除。 |
| `camera_id` | `INTEGER` | 可空，FK → `cameras.id`。 |
| `lens_id` | `INTEGER` | 可空，FK → `lenses.id`。 |
| `captured_at` | `TEXT` | 可空。拍摄地的本地日期时间，日期筛选按该值执行。 |
| `timezone_offset` | `TEXT` | 可空。拍摄地的 UTC 偏移，有值时须同时有 `captured_at`。 |
| `exposure_seconds` | `REAL` | 可空，有值时大于 0。曝光时间，单位为秒。 |
| `f_number` | `REAL` | 可空，有值时大于 0。光圈 F 值。 |
| `focal_length_mm` | `REAL` | 可空，有值时大于 0。焦距，单位为毫米。 |
| `exposure_bias_ev` | `REAL` | 可空。曝光补偿，单位为 EV，可为负数。 |
| `iso` | `INTEGER` | 可空，有值时大于 0。ISO 感光度。 |
| `source` | `TEXT` | 非空。取值 `exif`、`manual`、`none`，分别表示 EXIF、手动编辑和无信息。 |

#### `cameras` 相机字典与 `lenses` 镜头字典

两张表结构相同，分别在各自节点上按厂商与型号组合去重。`UNIQUE(make, model)` 保证组合唯一，`CHECK` 保证品牌和型号至少一个非空字符串。单个缺失值用空字符串表示，设备信息全部未知时，对应拍摄记录中的设备外键为 `NULL`。

| 字段 | SQLite 类型 | 约束与含义 |
| --- | --- | --- |
| `id` | `INTEGER` | PK。节点内部的设备编号。 |
| `make` | `TEXT` | 非空。相机或镜头品牌。 |
| `model` | `TEXT` | 非空。相机或镜头型号。 |

#### `image_embeddings` 按模型保存的向量

| 字段 | SQLite 类型 | 约束与含义 |
| --- | --- | --- |
| `image_id` | `TEXT` | 非空，FK → `images.id`，级联删除。与 `model` 构成 PK。 |
| `model` | `TEXT` | 非空，复合 PK 的一部分。模型名由应用校验。 |
| `dimension` | `INTEGER` | 非空，值大于 0。应用按模型写入对应维度。 |
| `vector` | `BLOB` | 非空。小端归一化 `float32` 数据，长度为 `4 × dimension` 字节。 |
| `source` | `TEXT` | 非空。取值 `extracted`、`manual`、`legacy`，分别表示图片提取、手动提交和从旧单表迁入。 |
| `updated_at` | `TEXT` | 非空。向量的生成或更新时间。 |

#### `datasets`、`categories`、`tags` 与 `image_tags`

| 表 | 字段 | SQLite 类型 | 约束与含义 |
| --- | --- | --- | --- |
| `datasets`、`categories`、`tags` | `id` | `INTEGER` | PK。节点本地的字典编号。 |
| `datasets`、`categories`、`tags` | `name` | `TEXT` | 非空，唯一，名称非空。标签长度为 1–40 字符。 |
| `image_tags` | `image_id` | `TEXT` | 非空，复合 PK 的一部分，FK → `images.id`，随图级联删除。 |
| `image_tags` | `tag_id` | `INTEGER` | 非空，复合 PK 的一部分，FK → `tags.id`。 |

每张图有一个数据集、一个类别和最多 12 个应用接受的标签。标签名精确匹配，多个标签须同时满足。浏览请求用逗号分隔的 `tags`，搜索 JSON 可用 `tags` 数组。标签筛选与拍摄和文件条件一起在节点 SQL 中执行。改标签时在一个事务内替换关联，字典行保留。

#### `image_revisions` 图片修订记录

| 字段 | SQLite 类型 | 约束与含义 |
| --- | --- | --- |
| `image_id`、`revision` | `TEXT`、`INTEGER` | 非空，复合 PK。图片外键级联删除，版本大于 0。 |
| `action` | `TEXT` | 非空，取值为 `import`、`update`、`migration`。 |
| `changed_fields` | `TEXT` | 非空，JSON 数组。记录变更字段名，导入和迁移基线使用空数组。 |
| `snapshot` | `TEXT` | 非空，JSON 对象，记录该版本的文件名、数据集、类别、标签及 SHA-256。 |
| `recorded_at` | `TEXT` | 非空，取记录的更新时间。 |

修订历史保留元数据摘要，原图和向量仍由业务表保存。迁移时从现有版本号建立一条基线。编辑成功后新增修订，冲突或失败时与图片写入一起回滚。删除图片时也删除修订历史。

### 索引与迁移

| 表 | DDL 中额外声明的索引列 | 用途 |
| --- | --- | --- |
| `fragmentation_rules`、`fragments`、`fragment_allocations`、`placements`、`dataset_routes` | `(relation_name)`、`(strategy)`、`(node_id)`、`(shard)`、`(shard)` | 支持目录父键反查、节点分片计数和分片规划。 |
| `images` | `(dataset_id, category_id, id)`、`(dataset_id, id)`、`(category_id, id)`、`(shard)` | 支持数据集、类别和分片筛选，以及按编号分页。 |
| `image_tags` | `(tag_id, image_id)` | 从标签反查图片，复合主键支持从图片读取标签。 |
| `image_capture` | `(captured_at, image_id)`、`(camera_id, image_id)`、`(lens_id)` | 支持拍摄时间和设备关联查询。 |
| `cameras` | `(model COLLATE NOCASE)` | 支持忽略大小写的型号匹配。 |

协调库和节点库都启用 WAL，日常连接启用外键。协调目录库当前版本为 **2**。从有旧目录表的版本 0 或 1 启动，先保存 `catalog.before-v2.sqlite`，再事务性迁移节点编号、分片编号、节点归属、写入分配及查询路由。版本 1 的数据集登记时间会一同迁移，版本 0 的数据集名称由已有路由和分配恢复。迁移前后的图片编号和存储节点文件沿用原值。协调库通过 `foreign_key_check` 后提交版本号。

节点库当前版本为 **4**。版本 0/1 的旧单表库先保存 `*.before-v2.sqlite` 并拆表，已有版本 2 或 3 的库保存 `*.before-v4.sqlite`。早于版本 3 的库从原图补算新版向量，无法解码的旧图保留已有数据和旧向量。为重建 SQLite 父表，节点迁移连接在事务开始前关闭外键强制检查，在提交前执行 `foreign_key_check`。发生异常时回滚该库，成功校验后写入版本号。
