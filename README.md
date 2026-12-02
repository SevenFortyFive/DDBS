# 分布式图片向量数据库

项目用一个协调节点和三个独立的 SQLite 存储节点实现分布式图库。课程设计分为 DDB 设计和应用设计。

| 部分 | 项目中的内容 |
| --- | --- |
| DDB 设计 | 从普通用户查询和管理员维护的需求出发，定义全局关系、分片及节点分配，再落实到各节点的表、主外键和索引。 |
| 应用设计 | 定义图库浏览、图片与向量检索、记录详情和导入维护。浏览和检索共用数据集路由、选择条件和结果投影。 |

## 启动

Windows 可以运行 `.\start.cmd --seed-photos --seed` 导入实拍案例和合成示例。脚本会准备 `database-hw` 环境并打开 [本机页面](http://127.0.0.1:8760/)。停止集群可在启动窗口按 Ctrl+C，或运行同目录的 `stop.cmd`。

也可以在 Conda Prompt 中手动启动。

```powershell
conda create --name database-hw --override-channels --channel conda-forge python=3.11 pip
conda activate database-hw
python -m pip install -r requirements.txt
python run.py launch --seed-photos --seed
```

管理员密码显示在启动窗口。也可在启动前设置 `VECTOR_DB_ADMIN_PASSWORD`。默认混合策略使用 `.data/hybrid/`。独立演示可传 `--data-dir`，已有目录继续沿用原策略和分片映射。

已有目录在启动时自动升级协调库。从版本 3 升级时保存 `catalog.before-v4.sqlite`。升级沿用原图片编号及分片。升级时请一起重启协调进程和存储进程。

## 课程演示

课堂成片共 9 个章节、约 2 分钟，按导入、点查、目录与节点核对、浏览翻页、修改删除、跨节点检索、查询优化的顺序走一遍真实界面。先导入实拍案例与合成示例，登录管理员，打开[录制页](http://127.0.0.1:8760/?demo=record#search)。可先「预演」，再点「录制成片」并在共享窗口选择当前标签页。录制器把页面合成为固定 16:9 画面：左上角是当前章节，底部是字幕，指针与被强调的控件始终可见；结束后自动下载成片。

录制器写出的是浏览器分段 MP4，容器缺少完整索引，播放器往往无法拖动进度条。用 `presentation-work/record-tools/finalize.mjs`（或任意 ffmpeg）重新编码即可得到可拖动、可嵌入的成片，直接覆盖 `docs/classroom-demo.mp4`：

```powershell
node presentation-work/record-tools/finalize.mjs <下载的 classroom-demo-raw.mp4> image-vector-db/docs/classroom-demo.mp4
```

演示脚本会先清空 `课堂演示` 数据集里上一次预演留下的记录，导入的一张图在「修改与删除」章节末尾被删除。若中途失败，下次运行前的清理会恢复现场。逐章讲稿见[演示录制脚本](docs/demo-recording-script.md)。

1. 登录管理员，打开「数据库设计」，查看节点在线状态、分片分配和数据量。在「节点数据库」选择存储节点或协调目录库，再选择数据表，即可分页浏览实际记录。图片文件可点开查看，向量显示前六个分量。展开「字段与外键」或「物理存储与索引」可查看表结构。
2. 在「图片管理」按数据集筛选，再打开一张图片查看详情。普通用户从「图库浏览」进入同一图库。浏览页只请求卡片字段，详情按图片编号定位所属节点，读取拍摄信息、标签和所选向量。
3. 在「以图搜图」选择一张图库图，将数据集设为 `Flowers`，勾选「对比优化计划」并检索。页面比较全节点广播、水平裁剪、水平裁剪加垂直投影的访问节点数、评分条数、回传量和 Top-K 一致性。
4. 将数据集改为 `General`，观察多个分片的查询归并。也可以在详情中选择「用此向量检索」，使用相同的查询优化路径。

合成示例共 18 张。`Flowers` 和 `Coast` 各有 3 张图片，各用一个分片。`General` 有 12 张图片，分布在三个分片。重现对照时请保持节点在线及数据稳定。使用默认的混合策略时，管理员可在导入框填写 1–64 的目标分片数。给已有数据集填写更大的值会在线追加分片，已有图片保留原位置。新分片可以与旧分片共享物理节点。

### 模拟多个站点

```powershell
.\start.cmd --seed
```

协调节点与节点 1 初始位于站点 1，节点 2 和 3 初始分别位于站点 2、3。默认每次跨站请求从 40–120 毫秒均匀抽取一次附加往返延迟，站内请求的附加延迟为 0。`--node-sites 1,2,2` 可让节点 2 和 3 同属站点 2，设置会写入目录。可用 `--site-delay MIN_MS MAX_MS` 自定义范围，传入 `--site-delay 0 0` 可关闭模拟延迟。

「数据库设计」显示站点归属。「以图搜图」勾选「对比优化计划」后，比较 `Flowers` 与 `General` 的访问站点数、跨站请求数及查询耗时。同一次对照中，各执行计划共享每个节点的延迟抽样。

## 查询优化

- **水平裁剪**。将数据集条件与分片目录匹配，跳过不相关分片。只命中一个节点时，协调节点直接采用该节点返回的有序结果。命中多个节点时，归并浏览页或局部 Top-K。
- **垂直投影**。按筛选条件和输出字段选择所需列组。默认图卡读取主记录和分类信息。拍摄信息参与筛选时，节点读取对应列组并在本地筛选。向量列组用于相似度评分，原图和完整详情按需加载。
- **接口**。`GET /api/images?dataset=Flowers&projection=card` 和 `POST /api/search` 的 `projection: "card"` 使用同一投影。API 默认仍提供完整摘要。搜索接口接受图片或指定模型维度的向量。

## 其他运行选项

- `--seed-photos` 导入 132 张 Wikimedia Commons 实拍参考图，网页另提供 6 张查询图。实拍案例可以离线演示。[图片来源与许可](demo_photos/manifest.json)
- `--strategy dataset` 为每个数据集创建一个写入分片。`--strategy hash` 按记录键分布到固定分片，数据集查询广播至各节点。默认 `hybrid` 支持按数据集选分片后在其中哈希。
- 运行 `.\start.cmd --resnet` 可启用 512 维 ResNet-18 向量。手动启动需要 `requirements-resnet.txt` 和 `python run.py launch --resnet`。启用时会补算已有图库中缺少的向量。

需求、开发大纲、架构和演示材料见 [项目文档](docs/README.md)。应用接口与数据库表见 [架构文档](docs/architecture.md)。

## 核对与修复路由

`verify` 核对默认混合策略的节点库是否与协调目录一致。`gc-routes` 默认预览空路由和缺失路由。停止集群后可应用修复。其他数据目录给每条命令加 `--data-dir <路径>`。

```powershell
python run.py verify
python run.py gc-routes
python run.py gc-routes --apply
```

## 验证

```powershell
python -m unittest discover -s tests -v
Get-ChildItem web -Recurse -Filter *.js | ForEach-Object {
  Get-Content $_.FullName -Encoding UTF8 -Raw | node --input-type=module --check
}
```

`python benchmark_vectors.py` 可复现向量提取和评分的实验。
