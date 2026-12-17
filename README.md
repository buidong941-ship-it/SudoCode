# SUDO CODE 2026 | Harness Agent Call Center và Sudo Market

SudoCode gồm hai ứng dụng demo cho tư vấn bán hàng tiếng Việt: **Sudo Market** để thử luồng mua hàng trên web, và **Harness Agent Call Center** để đánh giá trợ lý có bộ nhớ giữa các cuộc gọi.

## Xem demo Sudo Market

Hỏi chat về máy lọc không khí, mở thẻ **AirPure Y**, thêm vào giỏ và xác nhận đơn COD. Khi nhân viên cập nhật đơn, khách xem được trạng thái mới trong tài khoản.

| 1. Tìm và lọc sản phẩm | 2. Hỏi trợ lý và xem thẻ gợi ý |
| --- | --- |
| [![Trang chủ Sudo Market mở thẳng danh mục: thanh tìm kiếm, bộ lọc, giá và tình trạng hàng](docs/media/sudomarket-home-v2.webp)](docs/media/sudomarket-home-v2.webp) | [![Trợ lý Sudo Market gợi ý sản phẩm bằng thẻ có ảnh và liên kết chi tiết](docs/media/sudomarket-chat-v2.webp)](docs/media/sudomarket-chat-v2.webp) |

Hai ảnh dùng danh mục BTC và dữ liệu demo. Trang chủ ưu tiên thanh tìm kiếm, ngành hàng và lưới sản phẩm thay cho banner lớn; mỗi thẻ cho thấy giá và tình trạng hàng của cửa hàng demo. Cách tìm rồi thu hẹp kết quả tham khảo [hướng dẫn tìm sản phẩm của Shopee](https://help.shopee.vn/portal/4/article/79283); lối duyệt theo ngành hàng tham khảo [danh mục trên Lazada Việt Nam](https://www.lazada.vn/). Bộ lọc còn hàng lấy cảm hứng từ [cách thu hẹp kết quả theo tình trạng hàng của Amazon Business](https://docs.business.amazon.com/docs/refining-search-results).

[Chạy trên máy](#chạy-nhanh-sudo-market) · [Thiết kế giao diện](storefront/README.md#thiết-kế-giao-diện) · [Phạm vi kiểm thử](storefront/VALIDATION.md) · [GitHub Actions](https://github.com/buidong941-ship-it/SudoCode/actions/workflows/ci.yml)

<details>
<summary>Video và ảnh luồng mua ở giao diện trước</summary>

[**Mở video demo giao diện trước (MP4)**](docs/media/sudomarket-demo.mp4). Video vẫn minh họa luồng hỏi chat, đặt COD và theo dõi đơn; bố cục không phải bản hiện tại.

![Chat gợi ý AirPure Y trong giao diện trước](docs/media/sudomarket-chat.webp)

![Xử lý đơn mua trong giao diện trước](docs/media/sudomarket-flow.webp)

Giọng thuyết minh tổng hợp bằng Piper TTS, giọng tiếng Việt vais1000; dữ liệu huấn luyện VAIS-1000 (CC BY 4.0, theo [model card](https://huggingface.co/rhasspy/piper-voices/blob/3d796cc2f2c884b3517c527507e084f7bb245aea/vi/vi_VN/vais1000/medium/MODEL_CARD)).

</details>

**Phạm vi demo:** Sudo Market chạy cục bộ; chat mặc định tra catalog BTC ngoại tuyến, không cần GPU hay khóa LLM. COD và phiếu hỗ trợ chỉ là dữ liệu mô phỏng, không phát sinh thanh toán, giao hàng hay cuộc gọi thật.

**Harness Agent Call Center** là bản nộp riêng, có bộ nhớ xuyên phiên qua Call Brief, công cụ nghiệp vụ qua MCP, ASR cho file ghi âm và dashboard Streamlit. Trên 86 kịch bản test nội bộ của Harness (R0), cấu hình có đọc bộ nhớ đạt **67/86 kịch bản**, so với **50/86** ở baseline không đọc bộ nhớ. [Xem báo cáo Harness](docs/BAO-CAO.md#2-full-so-với-baseline-r0). Đây không phải kết quả của Sudo Market.

## Chạy nhanh Sudo Market

Sudo Market là cửa hàng demo Flask/SQLite riêng. Khách có thể tìm sản phẩm BTC, nhận gợi ý từ chat, thêm vào giỏ, xác nhận đơn COD và xem trạng thái đơn. Nhân viên và quản trị viên đăng nhập bằng tài khoản riêng để vận hành cửa hàng.

Tại thư mục gốc repo, dùng Python 3.10 trở lên trong môi trường ảo đã kích hoạt:

```bash
python -m pip install -r storefront/requirements.txt
python -m storefront
```

Mở <http://127.0.0.1:5050>. Chat mặc định chạy offline theo catalog, không cần GPU hay khóa LLM. Đơn COD và phiếu hỗ trợ chỉ lưu trong môi trường demo, không thanh toán, giao hàng hay gọi điện thật. Xem [hướng dẫn Sudo Market](storefront/README.md) để khởi tạo tài khoản nhân viên và quản trị viên trước lần chạy đầu, và [phạm vi kiểm thử](storefront/VALIDATION.md) để biết những gì đã được kiểm chứng.

**Nếu muốn chạy agent/harness gốc hoặc dashboard Streamlit:** dùng hướng dẫn bên dưới, không dùng lệnh chạy storefront. Các cấu hình mô hình, số liệu và hướng dẫn Kaggle bên dưới thuộc bản nộp Harness Agent Call Center.

## 1. Bản nộp

| Hạng mục | Giá trị |
| --- | --- |
| Repo | <https://github.com/buidong941-ship-it/SudoCode> (công khai, cách clone ở [mục 3.0](#30-lấy-mã-nguồn)) |
| Profile đánh giá | `RUN_PROFILE=kaggle`, cấu hình đã dùng để đo. Server Linux: xem mục 3a, phải đặt thêm `QWEN_MODEL` |
| Cờ hành vi | Đã đặt sẵn trong `.env.example` (`ARCH=target`, `PLANNER_VARIANT=b2_jev`, `B2_TWO_TIER=1`…). Không cần sửa. |

## 2. Model và phần cứng

Mọi khóa và endpoint đọc từ biến môi trường. Repo không chứa khóa nào. Danh sách biến đầy đủ ở [.env.example](.env.example).

| Thành phần | Provider / model | Biến môi trường | Chạy ở đâu |
| --- | --- | --- | --- |
| Hiểu lời khách | DeepSeek, `deepseek-v4-flash` (tắt suy luận) | `DEEPSEEK_API_KEY`, `DEEPSEEK_BASE_URL`, `DEEPSEEK_MODEL` | API |
| Điều phối | TypeSafe, `jev-latest` | `TYPESAFE_API_KEY`, `JEV_MODEL` | API |
| Chọn ID câu đã duyệt để ghép câu trả lời | `Qwen/Qwen3-4B` qua vLLM (API kiểu OpenAI) | `QWEN_BASE_URL`, `QWEN_MODEL` | Tự host |
| Embedding RAG | `BAAI/bge-m3`; không nạp được thì dùng BM25 | `EMBED_MODEL`, `RAG_MODE` | Tự host |
| Che địa chỉ (NER) | `Keithsel/Aster-Vietnamese-NER-MiniLM` | `PII_NER` | Tự host, CPU |
| ASR | faster-whisper: GPU `large-v3` FP16, CPU `small` INT8 | `ASR_MODEL` | Tự host |
| TTS | Agent không dùng TTS. edge-tts chỉ dùng để sinh audio cho dataset | — | — |

**Phần cứng tối thiểu cho model tự host**

| Cấu hình | Yêu cầu |
| --- | --- |
| Khuyến nghị (đã dùng để đo) | Kaggle GPU T4 x2: GPU 0 chạy Qwen3-4B (vLLM, `VLLM_MAX_MODEL_LEN=8192`), GPU 1 chạy embedding. RAM ≥ 16 GB. |
| ASR | GPU khoảng 5 GB VRAM cho `large-v3`, hoặc CPU 4 nhân cho `small` (RTF 0,57 trên CPU Kaggle ở lần đo trong báo cáo) |
| Máy không GPU | Chạy được nếu Qwen ở máy khác (đặt `QWEN_BASE_URL`). Dùng `RAG_MODE=bm25`. |

**Tải trọng số** (cần Internet, nguồn Hugging Face):

| Model | Tải lúc nào |
| --- | --- |
| `BAAI/bge-m3` | `scripts/setup_env.sh` tải trước (`run_rag_eval.py --download`). Bắt buộc tải trước: RAG chỉ nạp model đã có trên máy, thiếu thì lặng lẽ dùng BM25. |
| `Qwen/Qwen3-4B` | vLLM tự tải khi `run_suite.py` bật server lần đầu |
| `Keithsel/Aster-Vietnamese-NER-MiniLM` | `scripts/setup_env.sh` tải trước và in `NER {... 'loaded': True ...}`. Nếu `loaded` là `False`, hệ thống vẫn chạy nhưng che địa chỉ chỉ bằng regex, khác cấu hình đã đo. |
| faster-whisper `small` / `large-v3` | tự tải ở lần chạy `asr/transcribe.py` đầu tiên |

## 3. Cài đặt

Chọn bộ phụ thuộc theo nhu cầu. Dùng `python -m pip install -r <tên-file>` trong môi trường Python của dự án.

| Mục đích | File |
| --- | --- |
| Agent B2, SQLite, MCP, NER | `requirements-core.txt` |
| Sudo Market (Flask/SQLite, chat offline mặc định) | `storefront/requirements.txt` |
| Dashboard Streamlit, đã gồm core | `requirements-ui.txt` |
| Bổ sung PostgreSQL hoặc pgvector cho core hay UI | `requirements-postgres.txt` |
| Agent đầy đủ gồm core, PostgreSQL và router Laya | `requirements.txt` |
| Đọc parquet khi khai thác từ vựng | `requirements-offline.txt` |
| Bổ sung Hypothesis cho các kiểm thử thuộc tính nội bộ | `requirements-test.txt` |

Trên Linux, `scripts/setup_env.sh` cài thêm ASR, RAG và chuẩn bị vLLM. Với `SETUP_LAYA=0`, script bỏ Laya và chỉ cài psycopg khi `DATABASE_URL` dùng PostgreSQL hoặc `RAG_STORE=pgvector`. Khi cài thủ công, thêm `faster-whisper` cho ASR hoặc `sentence-transformers numpy` cho RAG vector. Sau đó chạy `python run_rag_eval.py --download` nếu dùng RAG vector.

Qwen3-4B chạy qua vLLM, mà vLLM chỉ chạy trên Linux. Chọn đường cài theo máy:

| Máy | Cách chạy |
| --- | --- |
| **Kaggle** (khuyến nghị, mọi hệ điều hành qua trình duyệt) | [Hướng dẫn từng cell cho BTC](docs/HUONG-DAN-KAGGLE-BTC.md) |
| Server Linux có GPU, hoặc Windows 11 + WSL2 + GPU NVIDIA | mục 3a (trong WSL là Linux) |
| Windows / macOS không GPU | mục 3b, Qwen chạy ở máy khác |

### 3.0. Lấy mã nguồn

Repo công khai. Trên Kaggle, bật Internet rồi chạy cell sau một lần trong phiên mới.

```python
!git clone https://github.com/buidong941-ship-it/SudoCode.git /kaggle/working/repo
%cd /kaggle/working/repo
```

**Laptop hoặc server:**

```bash
git clone https://github.com/buidong941-ship-it/SudoCode.git
cd SudoCode
```

### 3a. Kaggle hoặc server Linux có GPU (Kaggle là cấu hình đã dùng để đo, khuyến nghị cho BTC)

Kaggle: notebook bật Internet, GPU **T4 x2** (bắt buộc hai GPU: GPU 0 cho Qwen, GPU 1 cho embedding; một GPU thì RAG tự chuyển sang BM25). Không chọn P100 vì vLLM không chạy được. Clone repo vào `/kaggle/working/repo` bằng cell ở mục 3.0, vì `/kaggle/input` chỉ đọc. Chạy Full + Baseline mất khoảng 1 phút mỗi kịch bản; cài đặt 10–15 phút. Gắn `DEEPSEEK_API_KEY` và `TYPESAFE_API_KEY` trong Kaggle Secrets rồi nạp vào môi trường ở cell đầu:

```python
import os
from kaggle_secrets import UserSecretsClient
for key in ("DEEPSEEK_API_KEY", "TYPESAFE_API_KEY"):
    os.environ[key] = UserSecretsClient().get_secret(key)
```

Từ thư mục gốc repo:

```bash
cp .env.example .env                     # server: điền khóa vào .env; Kaggle: khóa đã nạp từ Secrets
export RUN_PROFILE=kaggle                # server thuê: thay bằng dòng export bên dưới
SETUP_LAYA=0 bash scripts/setup_env.sh   # cài requirements, venv vLLM, tải bge-m3 và NER (Laya không dùng trong cấu hình nộp)
```

Trên **server thuê**, thay dòng `export` ở trên bằng:

```bash
export RUN_PROFILE=server QWEN_MODEL=Qwen/Qwen3-4B
```

`profiles/server.env` mặc định dùng `Qwen/Qwen3-8B-AWQ`, khác model trong báo cáo, nên phải đặt `QWEN_MODEL` như trên trước khi cài và chạy. Biến môi trường được ưu tiên hơn profile. Nhóm chỉ đo trên Kaggle; kết quả và độ trễ trên server có thể khác. Trong notebook Kaggle, mỗi lệnh `!` chạy trong một shell riêng nên `export` không giữ sang cell sau; hãy đặt biến bằng `os.environ` như trong [hướng dẫn Kaggle](docs/HUONG-DAN-KAGGLE-BTC.md).

`run_suite.py` ở mục 4 tự bật vLLM phục vụ Qwen3-4B trên GPU 0 và tắt khi xong.

### 3b. Máy cá nhân (chỉ để thử, không dùng cho số báo cáo)

Máy không GPU vẫn chạy được harness, nhưng Qwen3-4B phải chạy ở máy khác có GPU (ví dụ notebook Kaggle ở 3a giữ vLLM bằng `--keep-server`).

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install torch --index-url https://download.pytorch.org/whl/cpu
python -m pip install -r requirements-core.txt
Copy-Item .env.example .env              # điền DEEPSEEK_API_KEY, TYPESAFE_API_KEY
$env:PYTHONIOENCODING = 'utf-8'
$env:RUN_PROFILE = 'local'
$env:QWEN_BASE_URL = 'http://<máy-có-vLLM>:8000/v1'   # hoặc giữ 127.0.0.1 và mở SSH tunnel: ssh -L 8000:127.0.0.1:8000 <server>
$env:PII_NER = '1'; python -c "from core.pii import ner_preload, ner_status; ner_preload(); print(ner_status())"
```

`profiles/local.env` được nạp trước `.env` và không bị ghi đè, nên `QWEN_BASE_URL` phải đặt bằng biến môi trường như trên. Profile này cũng đặt `RAG_MODE=bm25` (không cần model embedding); muốn giống cấu hình đo thì cài `sentence-transformers`, chạy `python run_rag_eval.py --download` và đặt `$env:RAG_MODE = 'auto'`. Khi chạy mục 4 trên máy này, thêm `--serve never` vào lệnh `run_suite.py` để suite không tự bật vLLM. Các lệnh nhiều dòng ở mục 4 và 5 viết cho bash (Linux, WSL hoặc Git Bash), không dán thẳng vào PowerShell. Nếu chuyển sang Git Bash, kích hoạt lại môi trường bằng `source .venv/Scripts/activate` và đặt lại các biến ở trên bằng `export`.

**Nạp catalog và khởi tạo dữ liệu nền:** không có bước riêng. Catalog, tồn kho, khuyến mãi, CRM seed (`catalog/`) và chính sách (`policy/`) của BTC được đọc trực tiếp khi chạy. Database bộ nhớ (SQLite `data/memory.db`, hoặc Postgres qua `DATABASE_URL`) tự tạo bảng ở lần chạy đầu. Chỉ mục RAG dựng trong bộ nhớ lúc khởi động.

## 4. Chạy trên bộ test của BTC

### 4.1. Đặt dữ liệu

BTC đặt bộ test ẩn và audio private vào một thư mục theo cấu trúc sau. Tên thư mục tùy ý; ví dụ dưới dùng `btc_input/`.

```text
btc_input/
├── scenarios/                 # bộ kịch bản ẩn: mỗi kịch bản một file .json, cùng định dạng test_set/public_sample/
└── asr/                       # không bắt buộc, chỉ khi chấm ASR
    ├── ground_truth.json      # cùng định dạng asr/ground_truth.json
    └── audio/<id>.wav         # tên file = id hội thoại trong ground_truth.json (.wav/.mp3/.m4a/.flac)
```

### 4.2. Lệnh chạy

Hệ thống Full, Baseline và chấm điểm chạy bằng một lệnh. Suite tự bật vLLM, chạy hai cấu hình, gọi `eval/reference_eval.py` của BTC rồi tắt vLLM.

```bash
python scripts/run_suite.py --sets btc_input/scenarios --configs full baseline_no_memory \
       --router jev --generator qwen --extractor hybrid --transport mcp --tag btc --out runs/btc
```

Hai cấu hình dùng chung code, model và tham số. Baseline chỉ tắt quyền đọc bộ nhớ của phiên trước.

Kết quả nằm trong `runs/btc/scenarios/`. Tên thư mục con lấy theo phần cuối đường dẫn ở `--sets`; nếu BTC dùng tên khác thì thay `scenarios` trong các đường dẫn `runs/btc/scenarios/` bên dưới.

Nếu muốn chạy từng bước, dùng đúng dạng lệnh BTC yêu cầu. Khác với `run_suite.py`, `run_eval.py` không tự bật Qwen, nên phải bật trước và tắt sau khi chạy (bỏ hai lệnh `serve_llm.sh` nếu Qwen chạy ở máy khác):

```bash
bash scripts/serve_llm.sh start
python run_eval.py --scenarios btc_input/scenarios --config full               --out runs/btc/scenarios/full.jsonl
python run_eval.py --scenarios btc_input/scenarios --config baseline_no_memory --out runs/btc/scenarios/baseline_no_memory.jsonl
python eval/reference_eval.py --scenarios btc_input/scenarios --trace runs/btc/scenarios/full.jsonl \
       --baseline runs/btc/scenarios/baseline_no_memory.jsonl --out runs/btc/scenarios/report.json
bash scripts/serve_llm.sh stop
```

### 4.3. ASR trên audio

Chạy sau mục 4.2. Nếu cài theo mục 3b, cài thêm `python -m pip install faster-whisper` (mục 3a đã cài sẵn).

```bash
EXTRACTOR_BACKEND=rules python asr/transcribe.py --model small --device cpu --audio-dir btc_input/asr/audio --ground-truth btc_input/asr/ground_truth.json \
       --out runs/btc/asr/hypotheses.json --report runs/btc/asr/asr_report.json
cp btc_input/asr/ground_truth.json runs/btc/asr/
python eval/reference_eval.py --scenarios btc_input/scenarios --trace runs/btc/scenarios/full.jsonl \
       --baseline runs/btc/scenarios/baseline_no_memory.jsonl --asr runs/btc/asr --out runs/btc/report_asr.json
```

`EXTRACTOR_BACKEND=rules` để bước trích thực thể ASR dùng luật như lần đo trong báo cáo. Nếu bỏ biến này, giá trị `hybrid` trong `.env` khiến bước này gọi thêm Qwen. `--model small --device cpu` là cấu hình đã dùng cho số ASR trong báo cáo. Nên giữ `--device cpu` kể cả trên Kaggle GPU: khi nhóm chạy bằng GPU trên Kaggle, faster-whisper báo thiếu `libcublas.so.12`. `hypotheses.json` theo định dạng BTC. Pipeline: faster-whisper (tên sản phẩm trong catalog làm `initial_prompt`), rồi chuẩn hóa số tiền, SĐT, ngày (`asr/itn.py`), rồi trích thực thể. `asr_report.json` có thêm độ chính xác riêng cho số tiền và SĐT.

### 4.4. RAG (Recall@k)

Chạy sau mục 4.2 và cần `DEEPSEEK_API_KEY`. Nếu chỉ đo Recall@k, thêm `--no-generate` vào lệnh `run_rag_eval.py`. Khi đó không cần khóa, nhưng không đánh giá được câu trả lời và khả năng từ chối bằng DeepSeek.

```bash
python run_rag_eval.py --out runs/btc/rag_results.json
python eval/reference_eval.py --scenarios btc_input/scenarios --trace runs/btc/scenarios/full.jsonl \
       --baseline runs/btc/scenarios/baseline_no_memory.jsonl --rag runs/btc/rag_results.json --out runs/btc/report_rag.json
```

### 4.5. Kết quả

```text
runs/btc/scenarios/full.jsonl                 # trace theo schemas/trace_log.schema.json
runs/btc/scenarios/baseline_no_memory.jsonl
runs/btc/scenarios/report.json                # bảng A.6 của reference_eval
runs/btc/summary.md, summary.json             # bảng A.6 rút gọn của mọi bộ, chỉ run_suite.py ghi
runs/btc/suite.json                           # lệnh, cấu hình, thời gian chạy, chỉ run_suite.py ghi
runs/btc/asr/hypotheses.json, asr_report.json # nếu chạy 4.3
runs/btc/report_asr.json                      # nếu chạy 4.3, kết quả ở khóa "asr"
runs/btc/rag_results.json, report_rag.json    # nếu chạy 4.4, kết quả ở khóa "rag"
```

`questions[]` và `claims[]` trong trace do bộ trích của hệ thống sinh, cách trích mô tả ở [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) mục 2.2 và [docs/BAO-CAO.md](docs/BAO-CAO.md) mục 1.

### 4.6. Kiểm tra nhanh trên CPU

Sau khi cài `requirements-core.txt`, chạy từ thư mục gốc trên Windows, Linux hoặc Kaggle (thêm `!` trong notebook).

```bash
python tests/smoke.py
```

Lệnh chạy 7 kịch bản public qua MCP ở cả Full và Baseline, kiểm tra 39 lượt mỗi cấu hình và ghi `runs/smoke/sample/report.json`. Có thể dùng `bash tests/smoke.sh` hoặc thêm `--smoke` vào lệnh suite để kiểm tra trước. Bước smoke dùng luật và SQLite riêng, không cần khóa API. Lệnh suite chính vẫn cần các model theo cấu hình đã chọn.

## 5. Tái lập số trong báo cáo

### 5.1. Dataset của nhóm

Kịch bản, transcript, audio và nhãn ASR không nằm trong git. Có hai cách lấy:

1. **Tải gói đã sinh** (khuyến nghị, ra đúng bộ đã dùng trong báo cáo) từ thư mục Drive <https://drive.google.com/drive/folders/1OqP_eoAHhgoh3Gt3i_pYwyz8pMPhgmx6>, rồi giải nén ở thư mục gốc repo:
   ```bash
   pip install gdown
   gdown --folder https://drive.google.com/drive/folders/1OqP_eoAHhgoh3Gt3i_pYwyz8pMPhgmx6 -O _download
   tar -xzf "$(find _download -name dataset.tar.gz | head -1)"     # → dataset/
   tar -xzf "$(find _download -name asr_d01_d04.tar.gz | head -1)" # audio và kết quả ASR D01–D04 → dataset/asr_btc/
   tar -xzf "$(find _download -name runs.tar.gz | head -1)"        # tùy chọn: trace và ROLLUP của báo cáo → runs/
   ```
   Hoặc mở link bằng trình duyệt, tải `dataset.tar.gz` về gốc repo rồi `tar -xzf dataset.tar.gz`. Gói giải nén ra `dataset/scenarios/dev`, `dataset/scenarios/test`, `dataset/audio`, `dataset/asr`.
2. **Sinh bộ mới cùng định dạng:** dùng các script `resolver.py`, `naturalize.py`, `validate.py`, `export_transcripts.py` và `make_audio.py` trong `datagen/`. Template và lời viết lại của H24, H13 không nằm trong git, nên cách này không tạo lại đúng hai bộ trong báo cáo. Để tái lập số, dùng gói ở cách 1. Chi tiết ở [datagen/README.md](datagen/README.md).

Cách sinh, phân bố, hạn chế và cách xử lý thông tin cá nhân: [docs/DATASET.md](docs/DATASET.md), gồm cả phần audio.

### 5.2. Bảng Full / Baseline (A.6)

Chạy lệnh ở mục 4.2, thay `btc_input/scenarios` bằng thư mục bộ của nhóm:

| Bộ trong báo cáo | `--sets` |
| --- | --- |
| Dev (H24, 80 ca) | `dataset/scenarios/dev` |
| Test (H13 r7, 86 ca) | `dataset/scenarios/test` |

```bash
python scripts/run_suite.py --sets dataset/scenarios/dev dataset/scenarios/test \
       --configs full baseline_no_memory --router jev --generator qwen --extractor hybrid --transport mcp --tag r0 --out runs/r0
# → runs/r0/dev/…, runs/r0/test/… (trace + report.json mỗi bộ), runs/r0/summary.md (hai bộ cạnh nhau)
```

Trong `scripts/run_suite.py`, có thể viết gọn `--sets dev test` cho hai đường dẫn trên. `--sets sample` dùng `test_set/public_sample` có sẵn trong Git. Không trỏ `dataset/scenarios`, vì loader đọc cả thư mục con và sẽ gộp hai bộ làm một.

Số trong báo cáo được đo với prompt bộ hiểu trong `harness/understanding.py` của commit nộp, không cần áp overlay. Lần đo ghi sha256 bắt đầu bằng `4d96d4e7`, tính trên file xuống dòng kiểu CRLF (Windows). Clone trên Linux hoặc Kaggle dùng LF, nên `sha256sum` ra `b5a82380…`. Hai bản chỉ khác ký tự xuống dòng. Sau refactor, prompt và schema nằm trong `harness/understanding_schema.py`. Các hash trên chỉ dùng để đối chiếu bản đã đo.

### 5.3. Vòng cải tiến (vòng 0 → vòng 1)

Vòng 0 và vòng 1 dùng cùng code, model và bộ test. Chỉ khác ở gói cải tiến đã duyệt. Codex được team-01 ủy quyền rà và duyệt từng guide; team-01 là bên quyết định cuối cùng.

**Gói đã duyệt nằm sẵn trong repo**, không cần tải: [`improve/packages/understanding_guidance-82c4bae8913871bf/`](improve/packages/README.md) (hai guide soạn từ lỗi Full R0 trên Test, được duyệt theo quy trình trên). Gói là bất biến; harness kiểm `PACKAGE.json` và hash khi nạp, sai thì từ chối mở phiên. Mọi dòng trace R1 ghi `"package_hash": "82c4bae8913871bf"`.

```bash
# R0: không nạp gói (mặc định của .env.example), chạy ở mục 5.2

# R1: cùng code, model, bộ test; chỉ thêm gói đã duyệt. Đo trên Dev và Test, cả Full và Baseline
UNDERSTANDING_GUIDANCE_DIR="$PWD/improve/packages/understanding_guidance-82c4bae8913871bf" \
python scripts/run_suite.py --sets dataset/scenarios/dev dataset/scenarios/test \
       --configs full baseline_no_memory --router jev --generator qwen --extractor hybrid --transport mcp --tag r1 --out runs/r1
```

So hai vòng: so `runs/r0/<bộ>/report.json` với `runs/r1/<bộ>/report.json` (`<bộ>` là `dev` hoặc `test`) theo từng `scenario_id`, hoặc đặt hai file `summary.md` cạnh nhau. Kết quả và phân tích: [docs/BAO-CAO.md](docs/BAO-CAO.md) mục 3. Quay lui: để trống `UNDERSTANDING_GUIDANCE_DIR`.

Soạn gói mới (feedback → nháp → duyệt → đóng gói). `--by` ghi đúng bên đã duyệt:

```bash
python scripts/guidance_draft.py --root runs/c5/store --trace runs/r0/test/full.jsonl --report runs/r0/test/report.json
python scripts/guidance_loop.py approve --root runs/c5/store --id P-... --by "<người duyệt>"
python scripts/guidance_loop.py package --kind understanding_guidance --root runs/c5/store --name <tên> --by "<người duyệt>" \
       --out improve/packages/<tên>
```

### 5.4. ASR trong báo cáo

Sau khi cài đặt (mục 3) và tải dữ liệu (mục 5.1), chạy các lệnh sau bằng bash ở thư mục gốc repo. Trước tiên, cài đúng phiên bản đã dùng để đo 48 file của nhóm:

```bash
python -m pip install faster-whisper==1.2.1 ctranslate2==4.9.1 av==19.0.2 onnxruntime==1.32.0
```

**Audio của nhóm (48/120 file):**

```bash
# Tập 1: 24 file dùng trong lần sửa luật 04/10
EXTRACTOR_BACKEND=rules python asr/transcribe.py --model small --device cpu \
       --audio-dir dataset/audio --ground-truth dataset/asr/ground_truth.json \
       --limit 24 --out runs/asr/tap1.json --report runs/asr/report_tap1.json

# Tập 2: 24 file khác, không dùng trong lần sửa luật 04/10 (giới hạn: báo cáo mục 5.2)
EXTRACTOR_BACKEND=rules python asr/transcribe.py --model small --device cpu \
       --audio-dir dataset/audio --ground-truth dataset/asr/ground_truth.json \
       --exclude dataset/asr/hypotheses.json --limit 24 \
       --out runs/asr/tap2.json --report runs/asr/report_tap2.json
```

Trên Kaggle CPU, một lần chạy mất khoảng 15–20 phút cho mỗi tập. Hai lệnh chọn file cố định, không ngẫu nhiên. Giữ nguyên `dataset/asr/hypotheses.json`, vì lệnh thứ hai dùng file này để loại tập 1. Báo cáo lấy trung bình 3 lần chạy; để lặp lại, chạy mỗi lệnh 3 lần và đổi tên file ở `--out` và `--report` sau mỗi lần. WER/CER có thể khác nếu dùng CPU hoặc phiên bản thư viện khác; các phiên bản đã đo được ghi ở [docs/BAO-CAO.md](docs/BAO-CAO.md) mục 5.2. Các file `hypotheses*.json` và `report*.json` có sẵn trong `dataset/asr/` là của lần chạy cũ, không phải số trong báo cáo.

**D01–D04:** gói `asr_d01_d04.tar.gz` có audio do nhóm tạo bằng TTS, đầu ra ASR và report của lần đo ngày 28/11. Dùng `--rescore` để chấm lại đầu ra đã lưu. Lệnh này ghi đè file ở `--out`, nên cần chép file trước:

```bash
mkdir -p runs/asr
cp dataset/asr_btc/hypotheses.json runs/asr/d01_d04_rescore.json
EXTRACTOR_BACKEND=rules python asr/transcribe.py --rescore --ground-truth dataset/asr_btc/ground_truth.json \
       --out runs/asr/d01_d04_rescore.json --report runs/asr/report_d01_d04_rescore.json
```

Để nhận dạng lại từ audio (WER/CER có thể khác số trong báo cáo):

```bash
EXTRACTOR_BACKEND=rules python asr/transcribe.py --model small --device cpu \
       --audio-dir dataset/asr_btc/audio --ground-truth dataset/asr_btc/ground_truth.json \
       --out runs/asr/d01_d04.json --report runs/asr/report_d01_d04.json
```

## 6. Web demo

Web demo có kịch bản hai cuộc gọi C.6, Call Brief và dòng thời gian bộ nhớ. Cách mở trên laptop hoặc Kaggle: [mục 9](#9-mở-giao-diện-ui-trên-laptop-hoặc-kaggle).

## 7. Cấu trúc repo

```text
run_eval.py     chạy kịch bản, xuất trace
harness/        vòng lặp agent, Call Brief, bộ nhớ, guardrail
core/           cấu hình, client LLM, che PII
mcp_servers/    MCP công cụ thương mại + MCP bộ nhớ
asr/            ASR local + chuẩn hóa số
improve/        thu feedback, duyệt, đóng gói cải tiến
scripts/        run_suite, cài đặt, tải dữ liệu
  experiments/  phân tích các vòng F, F1b và D68
datagen/        sinh dataset của nhóm
ui/             web demo
eval/ catalog/ policy/ schemas/ rag/ simulator/ test_set/   file gốc của BTC, không sửa
docs/           kiến trúc, dataset, báo cáo
```

### 7.1. Tìm mã theo nghiệp vụ

| Khi cần xem | Bắt đầu từ |
| --- | --- |
| Vòng đời cuộc gọi | [CallSession](harness/agent.py) với `start()`, `turn()` và `end()` |
| Thứ tự xử lý và thời gian từng bước trong một lượt | [TurnPipeline](harness/turn_pipeline.py) |
| Hiểu lời khách | [Prompt và schema](harness/understanding_schema.py), [kiểm tra đầu ra](harness/understanding_validation.py), [điều phối](harness/understanding.py) |
| Thực thi bước Planner | [Bảng hành động](harness/plan_primitives.py) và [các module nghiệp vụ](harness/planning/) |
| Liên kết yêu cầu, chọn đơn và cấp quyền ghi | [request_binding.py](harness/request_binding.py), [request_orders.py](harness/request_orders.py), [request_authorization.py](harness/request_authorization.py) |
| Báo giá, giỏ hàng và biến thể | [pricing.py](harness/actions/pricing.py) |
| Đặt đơn, cập nhật địa chỉ và đổi trả | [order.py](harness/actions/order.py), [address.py](harness/actions/address.py), [exchange.py](harness/actions/exchange.py) |
| Hẹn gọi lại và chuyển máy | [contact.py](harness/actions/contact.py) |
| Nạp lịch sử và kiểm tra lại giá, tồn kho khi khách quay lại | [call_brief.py](harness/call_brief.py) |
| So sánh đơn hiện tại với nội dung khách đã xác nhận | [request_revision.py](harness/request_revision.py) và [request_state.py](harness/request_state.py) |
| Kiểm tra điều kiện mua, đổi hàng trước khi thực thi | [order_conditions.py](harness/order_conditions.py) và [plan_primitives.py](harness/plan_primitives.py) |
| Giao diện dùng chung | [render_workspace()](ui/app_v2.py) và [dashboard.py](ui/dashboard.py) |
| Khởi động Streamlit trên Kaggle | [ui_dashboard.py](kaggle/ui_dashboard.py) gọi [ui_tunnel.py](kaggle/ui_tunnel.py) |

## 8. Hồ sơ nộp

| Hạng mục | Tài liệu |
| --- | --- |
| Kiến trúc: sơ đồ, vòng lặp harness, bộ nhớ, danh sách tool, quyết định thiết kế | [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) |
| Dataset | [docs/DATASET.md](docs/DATASET.md) · [gói dữ liệu trên Drive](https://drive.google.com/drive/folders/1OqP_eoAHhgoh3Gt3i_pYwyz8pMPhgmx6) |
| Báo cáo đánh giá: bảng chỉ số, so baseline, R0/R1 và lý do R1 chưa tăng điểm, phân tích 10 ca sai, ASR | [docs/BAO-CAO.md](docs/BAO-CAO.md) |
| Chạy trên Kaggle từng bước | [docs/HUONG-DAN-KAGGLE-BTC.md](docs/HUONG-DAN-KAGGLE-BTC.md) |
| Gói cải tiến đã duyệt | [improve/packages/README.md](improve/packages/README.md) |

## 9. Mở giao diện (UI) trên laptop hoặc Kaggle

| Cách | Cần có | Qwen3-4B |
| --- | --- | --- |
| **9.1. Kaggle** (không cài gì trên máy) | GPU T4, 3 Secrets | chạy ngay trên Kaggle |
| **9.2. Laptop + Qwen trên Kaggle** | khóa DeepSeek, TypeSafe; một notebook Kaggle GPU T4 | gọi qua tunnel có khóa |
| **9.3. Laptop, không có Qwen** | khóa DeepSeek, TypeSafe | tắt, chỉ để xem; UI ghi rõ "khác cấu hình đo" |

Dùng bản clone sạch của repo và **không giải nén `runs.tar.gz`** (mục 5.1) vào bản này. UI đối chiếu code với bản freeze cũ trong `runs/freeze/` nếu có; code lệch thì nút **Bắt đầu cuộc gọi mới** bị khóa.

### 9.1. Kaggle

1. Tạo notebook, chọn **Accelerator: GPU T4 x2** và **Internet: On**.
2. **Add-ons → Secrets**: thêm và gắn vào notebook `DEEPSEEK_API_KEY`, `TYPESAFE_API_KEY`, `UI_PASSWORD` (mật khẩu tự đặt, ít nhất 8 ký tự). Thiếu một trong ba thì script dừng.
3. Chạy cell clone ở [mục 3.0](#30-lấy-mã-nguồn). Sau đó chạy cell sau ở chế độ tương tác, không dùng **Save & Run All**:

   ```python
   !cd /kaggle/working/repo && cp .env.example .env && python -u kaggle/ui_dashboard.py
   ```

   Script tự cài Streamlit và vLLM, bật Qwen3-4B rồi mở UI qua Cloudflare Tunnel. Lần đầu cần chờ cài vLLM và tải model.
4. Khi cell in `Link: https://….trycloudflare.com`, mở link và nhập `UI_PASSWORD`. Giữ cell chạy trong lúc dùng; dừng cell để tắt UI. Mỗi lần chạy lại có link mới.
5. Dữ liệu UI mất khi phiên Kaggle tắt. Muốn giữ thì bấm **Chuẩn bị dữ liệu UI để tải về** ở thanh bên, rồi **Tải ui_data.zip**.

### 9.2. Laptop, Qwen chạy trên Kaggle

**Bước 1. Bật Qwen trên Kaggle.** Tạo notebook GPU T4 x2, bật Internet, để **Private** và không chia sẻ output vì output có khóa truy cập. Chạy cell clone ở [mục 3.0](#30-lấy-mã-nguồn), rồi chạy:

```python
!cd /kaggle/working/repo && python -u kaggle/qwen_tunnel.py
```

Chờ cell in `QWEN_BASE_URL` và `QWEN_API_KEY`. Giữ cell chạy.

**Bước 2. Cài trên laptop** (chỉ làm lần đầu). Windows PowerShell:

```powershell
git clone https://github.com/buidong941-ship-it/SudoCode.git
cd SudoCode
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install torch --index-url https://download.pytorch.org/whl/cpu
python -m pip install -r requirements-ui.txt
Copy-Item .env.example .env
```

Mở `.env`, điền `DEEPSEEK_API_KEY` và `TYPESAFE_API_KEY`. Trên macOS/Linux, dùng `python3 -m venv .venv`, `source .venv/bin/activate` và `cp .env.example .env` cho các lệnh tương ứng.

**Bước 3. Mở UI** trong cùng cửa sổ terminal. Thay hai giá trị bằng kết quả ở bước 1:

```powershell
$env:PYTHONIOENCODING = 'utf-8'
$env:RUN_PROFILE = 'local'
$env:QWEN_BASE_URL = 'https://….trycloudflare.com/v1'
$env:QWEN_API_KEY = '<khóa in trên Kaggle>'
Remove-Item Env:UI_QWEN -ErrorAction SilentlyContinue
python -m streamlit run ui/dashboard.py --server.address 127.0.0.1
```

macOS/Linux:

```bash
export RUN_PROFILE=local QWEN_BASE_URL='https://….trycloudflare.com/v1' QWEN_API_KEY='<khóa in trên Kaggle>'
unset UI_QWEN
python -m streamlit run ui/dashboard.py --server.address 127.0.0.1
```

Mở <http://127.0.0.1:8501>. Đặt `QWEN_BASE_URL` bằng biến môi trường như trên, vì giá trị trong `.env` bị `profiles/local.env` ghi đè. Nhấn `Ctrl+C` để tắt UI. Độ trễ qua tunnel không so được với số trong báo cáo.

### 9.3. Laptop, không có Qwen

Cài như bước 2 của mục 9.2, rồi chạy:

```powershell
$env:PYTHONIOENCODING = 'utf-8'
$env:RUN_PROFILE = 'local'
$env:UI_QWEN = 'off'
python -m streamlit run ui/dashboard.py --server.address 127.0.0.1
```

macOS/Linux: `RUN_PROFILE=local UI_QWEN=off python -m streamlit run ui/dashboard.py --server.address 127.0.0.1`

### 9.4. Dùng UI

1. Kiểm thanh bên có dòng **Sẵn sàng tiếp nhận cuộc gọi** và không báo thiếu khóa API.
2. **Demo C.6:** chọn chạy tới cuộc 2 rồi bấm **Chạy demo từ đầu**. Cuộc 1 tư vấn, báo giá và khuyến mãi, khách hẹn hỏi người nhà. Cuộc 2 (3 ngày sau) hiện Call Brief, không hỏi lại thông tin cũ và chốt đơn. Nút này xóa bộ nhớ của **Khách demo** đang chọn trước khi chạy.
3. **Cuộc gọi:** bấm **Bắt đầu cuộc gọi mới**, nhập lời khách, rồi bấm **Kết thúc cuộc gọi** để lưu phiên. Gọi lại cùng SĐT để xem Call Brief.
   Lời khách cũng nhận được từ audio: ở khung **Lời khách từ audio** dưới ô chat, tải file (`.wav/.mp3/.m4a/.flac/.ogg/.webm`) hoặc ghi âm trực tiếp, bấm **Nhận dạng giọng nói** (faster-whisper `small` trên CPU, đổi bằng `UI_ASR_MODEL`), sửa lời nếu cần rồi bấm **Gửi thành 1 lượt** hoặc **Gửi mỗi dòng 1 lượt**. Lần đầu cần Internet để tải model.
4. **Bộ nhớ:** xem dòng thời gian của khách. Đổi **Chế độ** ở thanh bên để so có bộ nhớ với baseline.

| Hiện tượng | Cách xử lý |
| --- | --- |
| Thanh bên báo `code lệch freeze`, nút gọi bị khóa | Chạy từ một bản clone sạch khác, không có `runs/` |
| Thiếu khóa API | Laptop: điền `.env` rồi khởi động lại UI. Kaggle: kiểm Secrets đã gắn vào notebook |
| Lỗi kết nối Qwen | Kiểm cell Kaggle còn chạy; link đổi thì đặt lại `QWEN_BASE_URL`, `QWEN_API_KEY` và khởi động lại UI. Hoặc dùng mục 9.3 |
| Log `cloudflared_ui.log` hoặc `cloudflared_qwen.log` có lỗi `429` | Cloudflare tạm giới hạn việc cấp link. Chờ vài phút rồi chạy lại cell; nếu vẫn lỗi, tạo phiên Kaggle mới. Với UI, có thể dùng tạm mục 9.3 |
| Kaggle không in link | Kiểm Internet và GPU T4; xem `/kaggle/working/streamlit.log`, `vllm_tunnel.log` và `cloudflared_ui.log` (cùng thư mục) |
| Cổng 8501 đang được dùng trên laptop | Thêm `--server.port 8502` và mở <http://127.0.0.1:8502> |
