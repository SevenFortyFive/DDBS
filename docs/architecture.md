# 分布式图片向量数据库的逻辑结构

项目从图库浏览、相似检索和图片维护的需求出发，先定义全局关系，再设计分片与局部数据库。应用通过协调节点访问统一的图库，按请求选择所需节点、数据行和列组。[演示操作](../README.md#课程演示)

## DDB 分布式数据库设计

### 应用需求与全局模式

普通用户从全局图库浏览、筛选和检索图片。管理员还需要导入与维护图片、查看存储位置和数据库模式、核对查询优化效果。系统通过协调节点上的角色校验与结果投影提供这两个全局外模式。

| 层级 | 实现 |
| --- | --- |
| 全局外模式 | 普通用户和管理员的页面与 API 字段投影。 |
| 全局概念模式 | `global_schemas` 定义数据集、图片、文件、拍摄信息、向量、标签和修订关系。图片编号是全局关联键，节点本地分类和设备字典通过名称投影到全局关系。 |
| 分片模式 | `fragmentation_rules` 描述 `images` 的水平分片规则，`fragments` 登记分片。文件、拍摄信息和向量按图片键垂直分解，随主记录放在同一节点。 |
| 分配模式 | `fragment_allocations` 将逻辑分片映射到一个存储节点。 `placements` 记录数据集的写入分片，`dataset_routes` 记录查询必须覆盖的分片。 |
| 局部概念模式 | 每个节点独立维护图片、文件、向量及字典等 11 张 SQLite 表。主表和依赖数据在同一个本地事务内写入。 |
| 局部内模式 | 各节点使用独立的 SQLite 文件、B-tree 索引和 WAL。向量采用小端 `float32` BLOB。 |

### 分片与分配

| 策略 | 写入 | 按数据集查询 |
| --- | --- | --- |
| `hybrid` | 首次导入时确定该数据集的分片数，从已有分片较少的节点中分配，每个所选节点一个分片。按记录键哈希选取写入分片。 | 访问该数据集在 `dataset_routes` 中登记的分片。 |
| `dataset` | 按相同的分配规则为每个数据集创建一个写入分片。 | 访问该数据集在 `dataset_routes` 中登记的分片。 |
| `hash` | 每个节点固定一个分片，按记录键哈希分配。 | 广播到所有存储节点，再各自筛选数据集。 |

导入用数据集名和请求 UUID 生成确定的记录键，图片编号为 `s<分片号>-<记录键>`。重试同一请求可定位原记录。协调节点先登记查询路由，再写入存储节点。修改数据集归属时，协调节点为新数据集登记原分片，图片编号和物理位置保持稳定。旧路由可以保留，存储节点继续按当前数据集字段筛选。每个分片由一个节点持有。

### 局部数据库与进程

```mermaid
flowchart TB
    Browser[浏览器] -->|HTTP API| Coordinator[协调节点]
    Coordinator -->|模式与分片目录| Catalog[catalog.sqlite]
    Coordinator -->|分发节点查询| Storage[存储节点 1 至 3]
    Storage -->|各自读写| NodeDB[每节点独立的 SQLite 文件]
```

协调节点默认监听 `127.0.0.1:8760`，三个存储进程默认监听 `8761` 至 `8763`。默认数据库目录为 `.data/<strategy>/`。`run.py launch` 可指定 `--data-dir` 并等待当前版本的存储库就绪。SQLite 事务和读快照以单个数据库文件为边界。

管理员「数据库设计」页显示全局模式、分片规则与实际分配。「局部数据库」读取选定节点的列、主键、外键及索引，并显示实际 SQLite 文件、模式版本、日志模式和页大小。

### 逻辑站点与模拟延迟

协调节点固定在站点 1。`launch` 或 `coordinator` 的 `--node-sites` 按节点编号依次指定站点，每个节点属于一个站点。同站可以放多个节点。默认节点编号与站点编号一致。站点映射由协调进程配置，分片仍由目录中的节点分配决定。

`--site-delay MIN_MS MAX_MS` 接受 0–500 毫秒的闭区间，默认 `0 0`。内部客户端对每次跨站请求抽取一个整数延迟，并在调用节点前等待一次，模拟往返通信附加开销。并行查询在各节点任务中分别等待，同站调用的附加延迟为 0。延迟计入协调端请求耗时，存储节点的本地 SQL 耗时单独记录。

`GET /api/nodes` 返回 `coordinator_site`、`site_delay_ms` 和各节点的 `site`。管理员查询轨迹记录 `targeted_sites`、`cross_site_requests`，各节点项含 `simulated_delay_ms`。同一次优化对照为每个节点仅抽样一次，三个执行计划复用该抽样，实际等待只发生在各计划访问的节点上。

## 应用设计

### 应用定义

| 应用 | 输入与结果 | 需要访问的关系 |
| --- | --- | --- |
| 图库浏览 | 数据集、类别等条件和分页游标。返回卡片、匹配总数和下一页游标。 | 主记录和分类字典，以及筛选条件涉及的列组。 |
| 相似检索 | 查询图片或指定模型的向量、相同筛选条件及 Top-K。返回按相似度排序的卡片。 | 与浏览共用筛选。额外读取指定模型的向量用于评分。 |
| 图片详情 | 图片编号，可选择向量模型。返回文件属性、标签、拍摄信息及向量。 | 由编号定位一个节点，连接对应的垂直列组。点击缩略图或原图链接读取文件内容。 |
| 导入与维护 | 图片、数据集、类别及可选标签、拍摄信息。管理员可编辑或删除记录。 | 在所属节点同一事务更新图片与依赖数据，以版本号处理并发编辑。 |

### 统一查询优化

1. **水平裁剪**。浏览与相似检索均先在协调节点校验数据集等条件，按 `dataset_routes` 排除与选择条件不相容的分片，然后按分配表汇集到节点。单片在节点上使用 `i.shard = ?`，同一节点的多个分片使用 `IN`。查询无匹配分片时直接返回空结果。只剩一个分片时省去重构全局关系的并操作。即使同一节点有多个命中分片，也可直接采用该节点的有序结果。命中多个节点时，协调节点归并有序分页结果或局部 Top-K。
2. **垂直投影和选择下推**。两个应用共用节点端的筛选 SQL 和 `card` 投影。只请求卡片字段且条件仅涉及主记录时，节点访问主记录及类别、数据集字典，省去文件、拍摄和标签列组的重构连接。ISO、日期和设备等条件使用对应列组参与筛选，文件方向和格式条件使用文件表属性。检索先筛出候选，再读取指定模型向量计算余弦相似度，最后组装局部 Top-K 的卡片。多个列组使用图片编号关联。
3. **对照验证**。管理员可在同一检索上比较全节点广播加完整摘要、水平裁剪加完整摘要、水平裁剪加卡片投影。三种查询使用相同向量、条件和 Top-K。页面比较访问节点数、评分条数及实际 HTTP 回传正文，并核对结果编号顺序和分数（绝对容差 `1e-6`）。对照宜在数据稳定时执行，各次查询使用自己的节点读快照。

### 公开接口

| 公开 API | 作用 |
| --- | --- |
| `GET /api/session`、`POST /api/session`、`DELETE /api/session` | 查看角色、用密码登录、退出管理员会话。 |
| `GET /api/library` | 获取数据集和向量模型。 |
| `GET /api/images`、`POST /api/search` | 浏览和检索。默认摘要为 `summary`，网页使用 `projection=card`。检索以 JSON 提交投影。管理员可在检索中设置 `compare: true`，同时返回优化对照。 |
| `GET /api/images/{id}` | 读取图片详情与所选模型向量。管理员可读取存储位置和最多 20 条修订。 |
| `GET /api/images/{id}/content`、`GET /api/images/{id}/thumbnail` | 读取原图、缩略图。 |
| `POST /api/images/import` | 管理员每批导入 1–20 张图片，逐张返回结果。导入时提取特征与 EXIF，并生成缩略图。 |
| `PATCH /api/images/{id}`、`DELETE /api/images/{id}` | 管理员修改或删除记录。并发版本冲突返回 HTTP 409。 |
| `GET /api/nodes`、`GET /api/nodes/{id}/schema` | 管理员读取目录元数据、分片、节点状况和指定节点的真实 SQLite 模式。原有统计仍可通过 `GET /api/nodes` 的 `metadata` 读取。 |
| `POST /api/demo`、`POST /api/demo/photos`、`GET /api/demo/photos` | 管理员导入合成或实拍数据，用户可读取实拍案例清单。 |

管理员会话使用 `HttpOnly` Cookie。单独运行存储和协调进程时，需要为所有进程设置相同的 `VECTOR_DB_INTERNAL_TOKEN`，由至少 32 位随机字母、数字、下划线或连字符组成。`launch` 自动配置该值。

检索按模型名和维度匹配向量。默认 `spatial-texture-v2` 为 386 维，兼容的经典模型为 208 维。启用 ResNet 后，可选择 512 维向量。`run.py launch --resnet` 会对已有库中缺失的向量补算，写入前核对原图摘要以避免覆盖并发替换后的数据。

## 代码组织

| 路径 | 作用 |
| --- | --- |
| [`run.py`](../run.py)、[`start.cmd`](../start.cmd)、[`stop.cmd`](../stop.cmd) | 集群启停与示例初始化。 |
| [`vector_db/cluster/`](../vector_db/cluster/) | 协调查询、全局目录、分片路由与输入校验。 |
| [`vector_db/storage/`](../vector_db/storage/) | 节点 SQL、关系模式、索引与迁移、节点读写及补算。 |
| [`vector_db/network/`](../vector_db/network/) | API、角色会话、内部 HTTP 和节点客户端。 |
| [`vector_db/images/`](../vector_db/images/)、[`vector_db/ranking.py`](../vector_db/ranking.py) | 图片特征、拍摄信息、示例及排序。 |
| [`web/js/`](../web/js/) | 查询和展示、图片维护、数据库设计页、页面事件与会话。 |
| [`tests/`](../tests/)、[`benchmark_vectors.py`](../benchmark_vectors.py) | 查询、迁移和接口验证、向量性能基准。 |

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
