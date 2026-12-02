# 分布式图片向量数据库的逻辑结构

系统把每张图片及其相关记录存到一个存储节点，由协调节点提供统一的编号、查询和管理入口。需求与验收见[需求分析](需求分析.md)，设计过程见[项目开发大纲](project-development-outline.md)，操作步骤见[课程演示](../README.md#课程演示)。

## 进程与数据库模式

```mermaid
flowchart TB
    Browser[浏览器] -->|HTTP API| Coordinator[协调节点]
    Coordinator -->|读取和维护分片目录| Catalog[catalog.sqlite]
    Coordinator -->|按分片选择并调度| Storage[存储节点]
    Storage -->|独立事务和读快照| NodeDB[每节点独立的 SQLite 文件]
```

默认协调节点监听 `127.0.0.1:8760`，三个存储节点监听 `8761` 至 `8763`。在 `.data/<strategy>/` 下，协调端使用 `catalog.sqlite`，存储节点各自使用 `node-1.sqlite` 至 `node-3.sqlite`。`run.py launch --data-dir` 可指定数据目录。

| 模式 | 系统中的实现 |
| --- | --- |
| 全局外模式 | 普通用户可以筛选、分页、查详情和检索。管理员还可以导入、修改和删除，查看修订、存储位置、模式和查询轨迹。`CoordinatorHTTP` 根据会话角色控制操作和响应字段。 |
| 全局概念模式 | `catalog.py` 的 `GLOBAL_RELATIONS` 定义 7 个面向整个图库的关系。`datasets.name` 标识数据集，`images.id` 关联文件、拍摄信息、向量、标签和修订。类别和设备以名称提供给调用方。 |
| 分片模式 | `images` 按数据集、记录键哈希或两者组合做水平分片。各分片的图片主记录取并集得到全局图片关系。文件、向量和拍摄信息以图片编号关联，随主记录同置，在节点内按列组拆表。 |
| 分配模式 | `fragments.node_id` 记录每个分片的唯一属主，`dataset_shards` 分别记录写入候选和查询覆盖。`import_assignments` 固定混合策略下已经分配的记录键。 |
| 局部概念模式 | 每节点使用同一套 11 张关系表。分类、数据集、标签和设备字典使用节点本地键，依赖同库外键和级联删除保持完整性。 |
| 局部内模式 | 每节点以 SQLite 文件、WAL 和 B-tree 索引实现持久化与访问。原图与缩略图为 BLOB，向量为小端 `float32` BLOB。搜索在节点读事务内筛选并评分。 |

全局关系定义和分片规则由协调端代码提供，目录库持久化实际分片和路由。全局编号中的分片前缀用于定位逻辑分片，物理节点由目录映射。当前每个分片只有一个副本，节点之间没有复制、故障切换或在线搬迁。不同节点可以各自保存同名的分类和设备字典项，字典 ID 只在本库有效。

## 分片与请求流程

| 策略 | 分配与写入 | 带数据集条件的查询 |
| --- | --- | --- |
| `hybrid`（默认） | 先按数据集取得写入候选，再把记录键的 SHA-256 前 8 字节作为大端整数，对候选数取模。导入请求可将该数据集的目标分片数增至 1–64 范围内的更大值，已有分配仍有效。 | 读取该数据集 `query_enabled = 1` 的分片，再按属主节点分组。 |
| `dataset` | 为每个数据集创建一个写入分片。 | 同 `hybrid`。若图片从其他分片改入该数据集，查询可覆盖额外分片。 |
| `hash` | 每节点一个固定分片，记录键哈希对固定分片数取模。 | 向所有节点广播，由节点筛选数据集。 |

- **分配与扩片**。新分片优先分给该数据集已有写入分片较少的在线节点。并列时依次比较当前原图字节数、图片数、已分配分片数和节点编号。一个节点可以承载同一数据集的多个分片。节点数量由目录配置固定，扩片追加逻辑分片并保留既有物理分配。
- **导入与重试**。数据集名称与请求 UUID 生成记录键，图片编号采用 `s<分片号>-<记录键>`。混合策略优先读取 `import_assignments`，新键才使用当前候选计算。迁移前写入的记录可能还未登记，若旧候选算出的分片不同，会先在旧分片按原编号查找，再持久化所选位置。节点在单次事务中写入图片与关联记录，重复导入同一编号返回已有记录。
- **详情和维护**。从图片编号解析分片，再通过 `fragments.node_id` 直接定位属主。详情返回元数据和指定模型的向量，原图和缩略图走独立接口。修改数据集仅改变主记录的数据集归属，沿用原编号和分片。更新和删除可用 `expected_revision` 检查并发冲突，删除在节点事务内级联清理依赖行。
- **查询覆盖**。在按数据集裁剪的策略下，协调端先提交查询覆盖，再进行节点写入。新记录成功入库时保留覆盖，改数据集、删除和其他需要核对的操作依据该分片的实际库存清理。写入或库存查询结果无法确认时保留覆盖并设置 `route_dirty`，由停机维护重新核对。目录库和节点库各自提交事务。

### 查询优化

| 操作 | 执行路径 |
| --- | --- |
| 按编号点查 | 解析编号 → 查分片属主 → 访问一个存储节点。 |
| 条件浏览 | `hybrid` 或 `dataset` 带数据集条件时先裁剪分片。节点使用 `id > after` 和组合条件查询，每节点最多取页大小加一条，再按编号合并并返回下一页游标。 |
| 相似检索 | 复用分片裁剪与节点 SQL 筛选，按模型和维度读取候选向量并分批计算精确余弦相似度。各节点按统一规则返回局部 Top-K，协调端合并全局 Top-K。只有一个目标节点时沿用其结果顺序。 |
| 卡片与详情 | 浏览和检索可请求 `card` 投影，只取卡片需要的主记录和分类字段。筛选涉及文件、拍摄或标签时才按条件访问相应表；`summary` 读取完整摘要，原图和完整向量按需读取。 |

管理员检索可同时比较 `broadcast`（全节点广播、完整摘要）、`horizontal`（水平裁剪、完整摘要）、`optimized`（水平裁剪、卡片投影）。三个计划使用同一个查询向量、筛选条件与 K，并核对结果编号、顺序和得分（绝对容差 `1e-6`）。指标包括访问节点和站点、跨站请求、评分数、节点响应正文大小和耗时。各节点的查询各自使用本地读快照，对照时使用稳定的数据。目标节点离线时，该次查询返回错误；裁剪后只访问健康节点的查询仍可完成。

### 节点监控和站点

「数据库设计」页显示各节点的在线状态、图片数、原图大小和 SQLite 页占用。分片分配表显示逐分片的图片数和原图字节数。在线空分片显示 0，离线数据量显示「—」。查询轨迹随管理员请求返回。

「节点数据库」可选择协调目录库或任一存储节点。表结构和表数据来自所选 SQLite 文件。管理员按主键顺序分页浏览实际行。每页在一次只读快照内读取总行数及数据列。图片 BLOB 显示字节数，可通过已有图片接口打开，向量额外显示前六个分量，超过 1000 个字符的文本以摘要显示。

协调节点位于站点 1。目录库保存存储节点的站点，初始值为节点编号。`--node-sites` 可覆盖并保存该配置。`launch` 和 `coordinator` 默认使用 40–120 毫秒的模拟跨站延迟。`--site-delay MIN_MS MAX_MS` 接受 0–500 毫秒，传入 `0 0` 可关闭。每次跨站请求在协调端等待一次抽样的附加时延，同站请求的附加时延为 0，本地 SQL 时间单独测量。同一次优化对照对每个节点共用一次抽样，只有访问该节点的执行计划才等待。

所有内部请求携带内部凭证和目标节点编号，接收方在读写前校验。导入时额外核对图片编号中的分片前缀与请求的分片号。节点库通过 SQLite 的 `application_id` 持久化节点身份，已有身份与启动参数不符时拒绝启动。旧节点库首次启动时按指定的节点编号登记。每个库文件最多由一个持有服务锁的进程负责读写，维护命令应用修复前会获取所有库的服务锁。

`run.py verify` 核对本地库的图片编号、节点身份、分片属主、导入分配与查询覆盖。`run.py gc-routes` 默认预览，停集群后加 `--apply` 可按全部节点库校正查询覆盖并清除待核对标记。发现错放或缺少节点库时拒绝应用。运行中的只读核查使用各库自己的快照，宜停机确认。

## 接口

| API | 作用 |
| --- | --- |
| `GET /api/session`、`POST /api/session`、`DELETE /api/session` | 查看角色、登录或退出管理员会话。 |
| `GET /api/library` | 数据集与向量模型选项。 |
| `GET /api/images`、`POST /api/search` | 浏览和检索。API 默认返回 `summary`，网页请求 `card`；管理员可在检索中设置 `compare: true`。 |
| `GET /api/images/{id}` | 图片详情与指定模型的向量。管理员还可读存储位置和最近 20 条修订。 |
| `GET /api/images/{id}/content`、`GET /api/images/{id}/thumbnail` | 读取原图或缩略图。 |
| `POST /api/images/import` | 管理员每批导入 1–20 张，逐张返回结果。`hybrid` 可传 `partitions` 指定目标分片数。 |
| `PATCH /api/images/{id}`、`DELETE /api/images/{id}` | 管理员修改或删除记录。并发版本冲突返回 HTTP 409。 |
| `GET /api/nodes` | 管理员读取实时 `nodes`（在线节点包含 `fragments` 库存）、`shards`（`id` 和 `node_id`）、`uncertain_shards`（路由待核对的分片）、`datasets`（`write_shards` 和 `query_shards`）、`global_schemas`、`fragmentation_rule`、`max_partitions`、策略、站点和模型选项。 |
| `GET /api/nodes/{id}/schema`、`GET /api/catalog/schema` | 管理员读取所选存储节点或协调目录库的实际 SQLite 模式、物理设置和索引。 |
| `GET /api/nodes/{id}/rows`、`GET /api/catalog/rows` | 管理员按 `table`、`limit`（默认 10，最大 50）和 `offset` 只读分页，返回列名、行、总数和实际分页位置。 |
| `POST /api/demo`、`POST /api/demo/photos`、`GET /api/demo/photos` | 管理员导入合成或实拍数据，所有用户可读取实拍案例清单。 |

管理员会话使用 `HttpOnly` Cookie。独立运行协调和存储进程时，需设置相同的 `VECTOR_DB_INTERNAL_TOKEN`（至少 32 位，由随机字母、数字、下划线或连字符组成）。`launch` 自动设置。

向量按模型名和维度匹配。默认模型为 386 维，经典模型为 208 维，启用 ResNet 后可选 512 维。`run.py launch --resnet` 会为已有图片补算缺失向量，写入前核对原图摘要。

## 代码组织

| 路径 | 职责 |
| --- | --- |
| [`run.py`](../run.py)、[`start.cmd`](../start.cmd)、[`stop.cmd`](../stop.cmd) | 启停集群与导入示例。 |
| [`vector_db/cluster/`](../vector_db/cluster/) | `catalog.py` 管理分片目录，`coordinator.py` 编排业务和归并，`validation.py` 校验输入，`maintenance.py` 核对并修复路由。 |
| [`vector_db/storage/`](../vector_db/storage/) | `schema.py` 管理本地模式和迁移，`node.py` 执行节点读写，`queries.py` 提供筛选和字段投影，`writes.py` 提供行写入，`backfill.py` 补算 ResNet 向量，`connection.py` 管理连接、锁和备份。 |
| [`vector_db/network/`](../vector_db/network/) | `api.py` 路由 HTTP 请求，`access.py` 校验角色与内部凭证，`node_client.py` 负责调度、站点延迟与指标，`transport.py` 负责 HTTP 传输。 |
| [`vector_db/images/`](../vector_db/images/)、[`vector_db/ranking.py`](../vector_db/ranking.py) | 图像特征、拍摄信息、示例和排序。 |
| [`web/js/`](../web/js/) | 浏览、检索、维护和节点界面。 |
| [`classroom-recorder.js`](../web/js/classroom-recorder.js) | 由录制入口按需加载：把本标签页合成为 1920×1080 画面，顶部章节条、底部字幕与指针都在顶层，按 `classroom-demo-script.js` 的九个章节驱动页面，结束时导出成片。 |
| [`classroom-demo-script.js`](../web/js/classroom-demo-script.js) | 课堂演示脚本：章节、字幕与每步页面操作，按 `CHAPTER_SECONDS` 分配各章时长。 |
| [`tests/`](../tests/)、[`benchmark_vectors.py`](../benchmark_vectors.py) | 验证用例和向量性能基准。 |

## 数据库 E-R 图

[Draw.io 图集](database-design.drawio)包含全局概念、协调目录库、存储节点和查询路由。下面的图按数据库边界展示主干关系，字段和索引见数据字典。

### 协调目录库

```mermaid
erDiagram
    direction LR
    DATABASE_NODES ||..o{ FRAGMENTS : "承载"
    FRAGMENTS ||--o{ DATASET_SHARDS : "提供分片"
    DATASETS ||--o{ DATASET_SHARDS : "登记路由"
    FRAGMENTS ||--o{ IMPORT_ASSIGNMENTS : "固定导入位置"
    FRAGMENTS ||..o{ IMAGES : "跨库分片归属"
    CONFIG {
        TEXT key PK
        TEXT value
    }
    DATABASE_NODES {
        INTEGER id PK
        INTEGER site
    }
    FRAGMENTS {
        INTEGER id PK
        INTEGER node_id FK
        INTEGER route_dirty
    }
    DATASETS {
        TEXT name PK
    }
    DATASET_SHARDS {
        TEXT dataset PK, FK
        INTEGER shard PK, FK
        INTEGER write_enabled
        INTEGER query_enabled
        INTEGER legacy_write
    }
    IMPORT_ASSIGNMENTS {
        TEXT record_key PK
        INTEGER shard FK
    }
    IMAGES {
        INTEGER shard "位于独立存储库"
    }
```

目录库内四条关系均有 SQLite 外键。跨库关系 `images.shard` → `fragments.id` 由应用维护。节点编号来自启动配置，地址只由协调进程使用。目录与存储库通过数据集名称交换请求。

### 存储节点的主干关系

```mermaid
erDiagram
    direction TB
    DATASETS ||..o{ IMAGES : "收录"
    CATEGORIES ||..o{ IMAGES : "归类"
    IMAGES ||--o| IMAGE_FILES : "关联原图"
    IMAGES ||--o{ IMAGE_EMBEDDINGS : "关联模型向量"
```

`images` 使用图片编号作主键。文件表以图片编号作主键和外键，向量表以图片编号与模型名作复合主键。文件与向量随图片级联删除。图按 SQLite 声明的基数绘制，正常导入会同时写入文件、向量和拍摄行。

### 存储节点的扩展关系

```mermaid
erDiagram
    direction TB
    IMAGES ||--o| IMAGE_CAPTURE : "记录拍摄"
    CAMERAS |o..o{ IMAGE_CAPTURE : "使用相机"
    LENSES |o..o{ IMAGE_CAPTURE : "使用镜头"
    IMAGES ||--o{ IMAGE_TAGS : "附加标签"
    TAGS ||--o{ IMAGE_TAGS : "标记图片"
    IMAGES ||--o{ IMAGE_REVISIONS : "记录修订"
```

本组关系支持已上线的高级筛选、详情和修订查看。无 EXIF 的图片仍有一行 `source = 'none'` 的拍摄记录。删除图片时，相机、镜头和标签字典可供其他记录继续使用。

## 数据表和字段

`PK` 表示主键，`FK` 表示同库 SQLite 外键。复合主键以完整字段组保证唯一。

### 协调目录库的 6 张表

DDL 见 [`vector_db/cluster/catalog.py`](../vector_db/cluster/catalog.py)。

| 表 | 字段 | 约束与含义 |
| --- | --- | --- |
| `config` | `key TEXT`、`value TEXT` | `key` 为 PK，`value` 非空。保存 `strategy`、`node_count`，启动时校验拓扑兼容。 |
| `database_nodes` | `id INTEGER`、`site INTEGER` | `id` 为正整数 PK。`site` 非空，范围 1–8，初始值为节点编号。 |
| `fragments` | `id INTEGER`、`node_id INTEGER`、`route_dirty INTEGER` | `id` 为正整数 PK，`node_id` 非空且 FK → `database_nodes.id`。`route_dirty` 非空，为 0 或 1，默认 0，表示查询覆盖待核对。 |
| `datasets` | `name TEXT` | 非空且非空字符串的 PK。数据集名称也用于节点查询。 |
| `dataset_shards` | `dataset TEXT`、`shard INTEGER` | 非空，组成复合 PK；分别 FK → `datasets.name`、`fragments.id`。 |
| `dataset_shards` | `write_enabled INTEGER`、`query_enabled INTEGER` | 非空，取 0 或 1，默认 0，至少一项为 1。分别表示可选作导入分片和查询必须覆盖。 |
| `dataset_shards` | `legacy_write INTEGER` | 非空，取 0 或 1，默认 0，须小于等于 `write_enabled`。迁移时标记旧版写入候选，用于计算旧记录键的原分片。 |
| `import_assignments` | `record_key TEXT`、`shard INTEGER` | 记录键为非空 PK，分片为非空 FK → `fragments.id`。记录混合策略下已分配的导入键。 |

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
| `datasets`、`categories`、`tags` | `name` | `TEXT` | 非空且唯一。数据集和类别名称至少 1 字符；标签长度为 1–40 字符。 |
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
| `fragments`、`dataset_shards` | `(node_id)`、`(shard)` | 按节点统计分片，支持按分片反查数据集。 |
| `images` | `(dataset_id, category_id, id)`、`(dataset_id, id)`、`(category_id, id)`、`(shard)` | 支持数据集、类别和分片筛选，以及按编号分页。 |
| `image_tags` | `(tag_id, image_id)` | 从标签反查图片，复合主键支持从图片读取标签。 |
| `image_capture` | `(captured_at, image_id)`、`(camera_id, image_id)`、`(lens_id)` | 支持拍摄时间和设备关联查询。 |
| `cameras` | `(model COLLATE NOCASE)` | 支持忽略大小写的型号匹配。 |

协调库和节点库都启用 WAL，日常连接启用外键。协调目录库当前版本为 **4**。升级版本 3 时先保存 `catalog.before-v4.sqlite`，保留已有路由并记录旧写入候选。版本 0–2 先保存 `catalog.before-v3.sqlite`，在同一个事务中合并旧写入和查询路由并升级到版本 4。图片编号和分片编号沿用原值。哈希策略的查询覆盖由全部固定分片直接推导。

节点库当前版本为 **4**。版本 0/1 的旧单表库先保存 `*.before-v2.sqlite` 并拆表，已有版本 2 或 3 的库保存 `*.before-v4.sqlite`。早于版本 3 的库从原图补算新版向量，无法解码的旧图保留已有数据和旧向量。为重建 SQLite 父表，节点迁移连接在事务开始前关闭外键强制检查，在提交前执行 `foreign_key_check`。发生异常时回滚该库，成功校验后写入版本号。
