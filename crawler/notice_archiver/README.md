# 네이버 라운지 공식 게시판 아카이버

카운터사이드 네이버 게임 라운지의 공개 공식 게시글을 수집해 원문, 메타데이터, 본문 이미지와 검증 정보를 보존하는 Python 도구 모음입니다.

공지·이벤트 게시판과 공식 미디어 게시판은 저장 목적과 이미지 관리 방식이 달라 별도의 수집기로 처리합니다. 로그인 우회 기능은 없으며 Python 표준 라이브러리만 사용합니다.

## 도구 구성

| 파일 | 역할 |
| --- | --- |
| `naver_notice_archiver.py` | 공지·이벤트 7개 게시판의 목록, 상세 응답, 원문 HTML과 이미지를 로컬 아카이브로 수집 |
| `crawl_media_assets.py` | 공식 미디어 4개 게시판의 메타데이터와 이미지를 에셋 저장소 형식으로 수집 |
| `common_banners.json` | 게시판별 공용 배너를 `게시판 ID + SHA-256`으로 명시 |
| `common_banner_config.py` | 공용 배너 설정을 읽고 스키마, 게시판 ID와 SHA-256 형식을 검증 |
| `restore_missing_images.py` | 이전 검증본이 있을 때 자리표시자 이미지를 대조·복구 |

## 수집 대상

### 공지·이벤트

`naver_notice_archiver.py`가 다음 게시판을 수집합니다.

| 구분 | 게시판 | ID |
| --- | --- | ---: |
| 공지사항 | 공지사항 | 11 |
| 공지사항 | 업데이트&점검 | 12 |
| 공지사항 | GM노트 | 13 |
| 공지사항 | 사내 정책 | 14 |
| 공지사항 | 고객센터 | 15 |
| 이벤트 | 이벤트 안내 | 16 |
| 이벤트 | 이벤트 결과 | 17 |

### 공식 미디어

`crawl_media_assets.py`가 다음 게시판을 수집합니다.

| 게시판 | ID | 저장 폴더 |
| --- | ---: | --- |
| 가이드 웹툰 | 23 | `23-guide-webtoon` |
| 공식 웹툰 | 24 | `24-official-webtoon` |
| 공식 미디어 믹스 | 26 | `26-official-media-mix` |
| 일러스트/프로필 | 30 | `30-illustration-profile` |

두 수집기 모두 게시판 목록 API를 끝까지 순회한 뒤 각 글의 상세 정보와 본문 이미지 순서를 수집합니다.

## 실행 환경

- Python 3.10 이상
- 네이버 게임 라운지, 이미지 서버와 Internet Archive에 접속할 수 있는 인터넷 연결
- 수집할 이미지 전체를 저장할 수 있는 디스크 공간
- 별도 Python 패키지는 필요하지 않음

모든 JSON과 텍스트 파일은 UTF-8로 저장합니다.

## 공지·이벤트 수집

`naver_notice_archiver.py`가 있는 폴더에서 실행합니다.

```powershell
python .\naver_notice_archiver.py
```

기본 저장 위치는 프로젝트 루트의 `Notice`입니다. 다른 위치에 저장하려면 `--output-dir`을 지정합니다.

```powershell
python .\naver_notice_archiver.py --output-dir "D:\Archive\CounterSide_Notice"
```

중단된 수집을 이어서 실행할 수 있습니다.

```powershell
python .\naver_notice_archiver.py --resume
```

`--resume`은 게시판 목록을 다시 확인하고, 필수 파일과 메타데이터 및 이미지가 온전한 기존 글만 재사용합니다. 불완전한 글은 상세 정보와 이미지를 다시 처리합니다. 에셋을 다른 위치로 분리하기 전의 로컬 수집 결과에 사용해야 합니다.

각 게시판의 일부 글만 시험 수집할 수도 있습니다.

```powershell
python .\naver_notice_archiver.py `
  --max-posts-per-board 1 `
  --output-dir ".\output\notice-sample"
```

한 게시글 안의 이미지는 최대 8개 작업으로 병렬 다운로드할 수 있습니다.

```powershell
python .\naver_notice_archiver.py --resume --workers 4
```

기존 이미지를 재사용하지 않고 다시 받으려면 `--overwrite`를 사용합니다. `--resume`과 함께 지정하면 `--overwrite`가 우선합니다.

```powershell
python .\naver_notice_archiver.py --overwrite
```

### 공지·이벤트 옵션

| 옵션 | 기본값 | 설명 |
| --- | --- | --- |
| `--output-dir PATH` | 프로젝트 루트의 `Notice` | 저장 위치 |
| `--max-posts-per-board N` | 제한 없음 | 각 게시판에서 앞부터 N개만 수집 |
| `--max-posts N` | 제한 없음 | `--max-posts-per-board`의 별칭 |
| `--delay SECONDS` | `0.25` | 요청 사이의 대기 시간 |
| `--timeout SECONDS` | `30` | 요청 제한 시간 |
| `--retries N` | `3` | 요청별 최대 시도 횟수 |
| `--workers N` | `1` | 한 글에서 동시에 받을 이미지 수, 범위 `1~8` |
| `--resume` | 사용 안 함 | 검증을 통과한 기존 글 재사용 |
| `--overwrite` | 사용 안 함 | 기존 이미지도 다시 저장 |
| `--validate-only ARCHIVE_DIR` | 사용 안 함 | 네트워크 수집 없이 로컬 아카이브 검증 |
| `--deduplicate-images ARCHIVE_DIR` | 사용 안 함 | 기존 글 이미지를 SHA-256 공용 저장소로 통합하고 검증 |

`--validate-only`와 `--deduplicate-images`는 동시에 사용할 수 없습니다. 전체 옵션은 다음 명령으로 확인합니다.

```powershell
python .\naver_notice_archiver.py --help
```

## 공식 미디어 수집

```powershell
python .\crawl_media_assets.py
```

기본 저장 위치는 `CounterSide_Notice`와 같은 상위 폴더에 있는 `CounterSide_Notice_Assets`입니다. 게시글 하나를 처리할 때마다 게시판별 `posts.json` 체크포인트를 갱신하므로 중단된 작업을 이어갈 수 있습니다.

```powershell
python .\crawl_media_assets.py --resume
```

`--resume`은 기존 글의 게시판 ID, 실패 상태, 이미지 번호, 저장 경로, 파일 크기와 SHA-256을 검사한 뒤 온전한 글만 재사용합니다.

일부 글만 시험 수집하려면 다음처럼 실행합니다.

```powershell
python .\crawl_media_assets.py --max-posts-per-board 1
```

저장소 경로, 메타데이터에 기록할 에셋 기본 URL과 공용 배너 설정 파일을 직접 지정할 수도 있습니다.

```powershell
python .\crawl_media_assets.py `
  --assets-dir "D:\Archive\CounterSide_Notice_Assets" `
  --assets-base-url "https://example.com/CounterSide_Notice_Assets/main" `
  --common-banners ".\common_banners.json"
```

`--assets-base-url`은 이미지 레코드에 저장할 URL 접두사이며 파일 업로드를 수행하지 않습니다.

### 공식 미디어 옵션

| 옵션 | 기본값 | 설명 |
| --- | --- | --- |
| `--assets-dir PATH` | 인접한 `CounterSide_Notice_Assets` | 메타데이터와 이미지 저장 위치 |
| `--assets-base-url URL` | 설정된 GitHub Raw 기본 URL | 이미지 레코드에 기록할 기본 URL |
| `--common-banners PATH` | `common_banners.json` | 공용 배너 설정 파일 |
| `--delay SECONDS` | `0.25` | 요청 사이의 대기 시간 |
| `--timeout SECONDS` | `30` | 요청 제한 시간 |
| `--retries N` | `3` | 요청별 최대 시도 횟수 |
| `--workers N` | `4` | 한 글에서 동시에 받을 이미지 수, 범위 `1~8` |
| `--resume` | 사용 안 함 | 검증을 통과한 기존 글 재사용 |
| `--max-posts-per-board N` | 제한 없음 | 각 게시판에서 앞부터 N개만 수집 |
| `--validate-only` | 사용 안 함 | 네트워크 없이 미디어 메타데이터와 에셋 검증 |

```powershell
python .\crawl_media_assets.py --help
python .\crawl_media_assets.py --validate-only
```

`--max-posts-per-board`를 사용한 부분 수집이나 실패가 있는 실행에서는 기존 미디어 파일을 정리하지 않습니다. 제한 없는 전체 수집이 성공한 경우에만 더 이상 참조되지 않는 미디어 파일을 제거합니다.

## 저장 구조

### 공지·이벤트 로컬 아카이브

```text
Notice/
├─ manifest.json
├─ validation.json
├─ assets/
│  └─ images/
│     └─ <SHA-256>.<확장자>
├─ data/
│  ├─ boards.json
│  ├─ posts.json
│  └─ images.json
└─ boards/
   └─ <게시판 이름>/
      ├─ posts.json
      └─ posts/
         └─ <게시글 제목>/
            ├─ metadata.json
            ├─ source.json
            ├─ source_body.html
            ├─ content.html
            └─ index.html
```

- `manifest.json`: 공지·이벤트 수집 실행의 수량, 실패와 이미지 경고 요약
- `validation.json`: 로컬 파일 구조, 해시, 이미지 참조와 본문 변환 검증 결과
- `data/boards.json`: 수집한 게시판 분류와 게시판별 요약
- `data/posts.json`: 공지·이벤트 게시글의 통합 메타데이터
- `data/images.json`: SHA-256 공용 이미지 파일과 게시글별 참조 정보
- `boards/<게시판>/posts.json`: 해당 게시판의 게시글 메타데이터
- `metadata.json`: 정규화한 글 정보, 이미지 번호·원본 URL·SHA-256·크기·보존 상태와 본문 해시
- `source.json`: 목록 항목과 상세 API 원본 응답
- `source_body.html`: 상세 API가 반환한 SmartEditor 본문 원문
- `content.html`: 원문에서 이미지와 내부 글 링크를 저장 위치로 바꾸고 실행 요소를 정리한 파생 본문
- `index.html`: 게시글 정보와 파생 본문을 포함한 단일 HTML 문서

게시글 폴더명은 제목을 기준으로 만들며 Windows에서 사용할 수 없는 문자는 `_`로 바꿉니다. 제목은 최대 100자로 제한하며 대소문자를 무시한 중복이 있으면 글 번호를 붙여 구분합니다.

이미지는 글 안의 출현 순서대로 `metadata.json`에서 항상 `1`부터 번호를 기록합니다. 한 장인 경우에도 번호는 `1`입니다. 실제 파일은 SHA-256을 이름으로 사용해 `assets/images`에 한 번만 저장하고 여러 글의 메타데이터가 같은 파일을 참조할 수 있습니다. 이 통합은 정상적인 수집이 끝날 때 자동으로 실행됩니다.

### 공식 미디어 에셋

```text
CounterSide_Notice_Assets/
├─ media-manifest.json
├─ metadata/
│  ├─ 23-guide-webtoon/
│  │  └─ posts.json
│  ├─ 24-official-webtoon/
│  │  └─ posts.json
│  ├─ 26-official-media-mix/
│  │  └─ posts.json
│  └─ 30-illustration-profile/
│     └─ posts.json
└─ assets/
   ├─ 00-shared/
   │  └─ <SHA 앞 2자리>/
   │     └─ <SHA-256>.<확장자>
   └─ <게시판 저장 폴더>/
      └─ <글 번호>-<이미지 번호>/
         └─ <SHA-256>.<확장자>
```

- 게시판별 `posts.json`: API 수량, 완료 여부, 실패 목록과 각 글의 추출 메타데이터, `source_body`, 이미지 레코드
- `media-manifest.json`: 네 게시판의 완료 상태, 참조 수, 고유 파일 수, 용량, 저장 분류, 정리 여부와 실패 목록

공식 미디어 메타데이터는 수집과 재구성에 필요한 필드를 정규화해 저장합니다. 공지·이벤트 아카이브의 `source.json`과 달리 목록·상세 API 응답 전체를 별도 파일로 보존하는 구조는 아닙니다.

## 공용 배너 규칙

`common_banners.json`은 다음 조건을 모두 만족하는 이미지만 공용 배너로 분류합니다.

1. 설정에 정확한 `board_id`와 소문자 SHA-256 조합이 등록되어 있어야 합니다.
2. 등록된 게시판의 게시글이어야 합니다.
3. 해당 이미지가 게시글의 첫 번째 이미지여야 합니다.

조건을 만족하면 이미지를 `assets/00-shared/<SHA 앞 2자리>/<SHA-256>.<확장자>`에 한 번 저장하고 저장 분류를 `common-board-header`로 기록합니다.

설정에 없는 이미지는 같은 파일이 여러 글에서 반복되더라도 `assets/<게시판>/<글 번호>-<이미지 번호>/`에 각각 저장하고 `post-copy`로 기록합니다. 반복 횟수나 이미지의 시각적 유사성은 공용 배너 판정에 사용하지 않습니다.

설정 파일은 스키마 버전, 알려진 게시판 ID, 중복 항목과 64자리 소문자 SHA-256 형식을 검사하며 잘못된 항목이 있으면 수집을 시작하지 않습니다.

## 원본과 메타데이터

공지·이벤트 글에는 다음 정보를 함께 보존합니다.

- 게시판 ID와 이름, 글 번호, 제목과 폴더명
- 작성자, 작성일과 수정일
- 조회수, 댓글 수와 반응 수
- 고정 글 여부와 원문 주소
- 본문 이미지의 순서, 원본 URL, 로컬 경로, 확장자, 크기, SHA-256과 보존 상태
- 원본 SmartEditor HTML 및 목록·상세 API 원본 응답
- 원문 본문과 변환 본문의 SHA-256

공식 미디어 글에는 게시판과 글 정보, 원문 본문, 이미지 순서와 저장 위치, SHA-256, 크기, 저장 분류와 기본 URL을 게시판별 체크포인트에 기록합니다.

## 이미지 실패 처리

실시간 이미지 다운로드가 실패하면 같은 원본 URL의 Internet Archive 보관본을 확인합니다. 보관본을 확보하면 원래 번호를 유지하고 `wayback` 상태로 기록합니다.

원본과 보관본을 모두 확보하지 못하면 이미지 번호와 원본 URL을 보존하는 로컬 SVG 자리표시자를 만듭니다. 자리표시자가 하나라도 남아 있으면 로컬 검증의 `ok`는 `false`입니다. 외부 동영상이나 오디오는 파일 누락이 아니라 인터넷 연결이 필요한 항목으로 경고에 기록합니다.

## 이전 검증본에서 이미지 복구

`restore_missing_images.py`는 이전에 검증한 별도 보존본이 있을 때만 사용하는 복구 도구입니다. 현재 아카이브의 자리표시자와 이전 파일을 글 번호, 이미지 번호, 원본 URL과 SHA-256으로 대조한 뒤 일치하는 파일만 복사합니다.

```powershell
python .\restore_missing_images.py `
  --archive-dir "D:\Archive\CounterSide_Notice\Notice" `
  --fallback-archive-dir "D:\Archive\old\CounterSide_Notice\Notice" `
  --fallback-assets-dir "D:\Archive\old\CounterSide_Notice_Assets"
```

복구 후에는 공지·이벤트 이미지를 다시 SHA-256 공용 저장소로 통합하고, 사용하지 않는 자리표시자를 제거한 뒤 `validation.json`을 갱신합니다. 이전 검증본이 없거나 대조 조건이 맞지 않으면 복구할 수 없습니다.

전체 옵션은 다음 명령으로 확인합니다.

```powershell
python .\restore_missing_images.py --help
```

## 검증과 완료 상태

### 공지·이벤트

```powershell
python .\naver_notice_archiver.py --validate-only "..\..\Notice"
```

검증기는 다음 항목을 확인하고 `validation.json`을 갱신합니다.

- API 수량과 저장 수량
- 필수 JSON·HTML 파일과 JSON 파싱 가능 여부
- 게시글과 게시판의 연결 정보
- 이미지 번호의 `1`부터 시작하는 연속성
- 이미지 파일의 존재 여부, 크기와 SHA-256
- 공용 이미지 참조와 미참조 파일
- 원문 및 변환 본문의 해시와 구조
- 실행 가능한 스크립트·이벤트 속성과 안전하게 복원한 YouTube 항목
- Wayback 복구 파일과 자리표시자 수

`manifest.json.complete`는 요청한 공지·이벤트 게시글 처리가 끝났는지를 나타냅니다. `manifest.json.media_complete`는 공식 미디어 게시판 상태가 아니라 이 수집에서 이미지 경고가 없었는지를 나타냅니다. 로컬 아카이브의 최종 판정은 `validation.json.ok`를 확인합니다.

### 공식 미디어

```powershell
python .\crawl_media_assets.py --validate-only
```

검증기는 게시판별 체크포인트와 `media-manifest.json`을 비교하고 다음 항목을 확인합니다.

- 네 게시판의 API 수량, 저장 수량, 완료 상태와 실패 목록
- 이미지 번호의 연속성과 저장 분류
- 공용 배너 설정과 실제 첫 이미지의 일치 여부
- 이미지 경로, 파일 존재 여부, 크기와 SHA-256
- 참조 수, 고유 파일 수, 총용량과 미참조 파일
- 완료되지 않은 `.part` 임시 파일

공식 미디어 수집의 완료 여부는 `media-manifest.json.complete`와 검증 결과의 `ok`로 판단합니다. `--validate-only`는 네트워크 요청 없이 현재 로컬 파일만 검사합니다.

## 이용 시 주의사항

- 공개 콘텐츠만 수집하며 삭제되었거나 비공개인 글은 새로 확보할 수 없습니다.
- 전체 수집은 요청 수와 데이터 용량이 크므로 충분한 시간과 공간을 확보해야 합니다.
- 부분 수집 결과는 전체 보존본의 완성 여부를 판단하는 용도로 사용할 수 없습니다.
- 수집 중인 폴더를 다른 도구로 이동하거나 이미지 파일을 제거하면 `--resume` 검증이 실패할 수 있습니다.
- 네이버 API나 SmartEditor 구조가 바뀌면 수집기와 검증 규칙을 함께 갱신해야 합니다.
- 원본 콘텐츠의 저작권과 이용 조건은 원저작자와 서비스 제공자의 정책을 따릅니다.
