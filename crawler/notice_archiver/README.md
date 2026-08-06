# 네이버 라운지 공식 게시판 HTML 아카이버

카운터사이드 네이버 게임 라운지의 공지·이벤트 게시판과 기존 웹툰 백업을 정적 HTML 아카이브로 구성하는 Python 도구입니다.

로그인 없이 공개된 게시글만 읽으며 Python 표준 라이브러리만 사용합니다.

## 수집 대상

크롤러에는 카운터사이드 공식 라운지의 게시판 ID와 분류가 명시되어 있습니다. 자유 게시판이나 이용자 게시판은 수집하지 않습니다.

```text
공지사항
├─ 공지사항       ID 11
├─ 업데이트&점검  ID 12
├─ GM노트         ID 13
├─ 사내 정책      ID 14
└─ 고객센터       ID 15

이벤트
├─ 이벤트 안내    ID 16
└─ 이벤트 결과    ID 17

공식 미디어
├─ 가이드 웹툰    ID 23
└─ 공식 웹툰      ID 24
```

공지·이벤트 게시판은 모든 목록 페이지를 순회하고 게시글 상세 응답과 본문 이미지를 저장합니다. 웹툰 게시판은 인접한 `CounterSide_Comics` 저장소의 메타데이터와 기존 이미지를 사용하므로 다시 추출하거나 변환하지 않습니다.

## 실행 환경

- Python 3.10 이상
- 네이버 게임 라운지와 이미지 서버에 접속할 수 있는 인터넷 연결
- 별도 Python 패키지는 필요하지 않음

## 실행 방법

`naver_notice_archiver.py`가 있는 폴더에서 실행합니다.

```powershell
python .\naver_notice_archiver.py
```

기본 저장 위치는 `CounterSide_Notice/Notice`입니다. 실행 위치와 관계없이 크롤러가 속한 프로젝트 루트를 기준으로 합니다. 다른 위치를 사용하려면 다음처럼 지정합니다.

```powershell
python .\naver_notice_archiver.py --output-dir "D:\Archive\COUNTERSIDE_공지_전체"
```

구조를 빠르게 확인하려면 각 게시판에서 최신 글 1개씩만 저장할 수 있습니다.

```powershell
python .\naver_notice_archiver.py `
  --max-posts-per-board 1 `
  --output-dir ".\output\게시판_표본"
```

이미 저장된 이미지가 있어도 다시 받으려면 `--overwrite`를 사용합니다.

```powershell
python .\naver_notice_archiver.py --overwrite
```

중간에 실행이 종료된 경우 `--resume`을 사용하면 `metadata.json`과 필수 파일이 모두 있는 글은 다시 요청하지 않습니다. 작업 중이던 불완전한 글만 이어서 처리합니다.

```powershell
python .\naver_notice_archiver.py --resume
```

이미지가 많은 게시글은 이미지 다운로드를 소수의 병렬 작업으로 처리할 수 있습니다. 번호와 본문 순서는 바뀌지 않으며 서버 부담을 고려해 `1~4` 정도를 권장합니다.

```powershell
python .\naver_notice_archiver.py --resume --workers 4
```

기존 아카이브만 다시 검사할 수도 있습니다. 검사 결과는 화면에 표시되고 해당 폴더의 `validation.json`도 갱신됩니다.

```powershell
python .\naver_notice_archiver.py `
  --validate-only "..\..\Notice"
```

기존 아카이브의 게시글별 이미지를 SHA-256 기반 공용 폴더로 통합할 수 있습니다. 새로 크롤링할 때는 이 작업이 자동으로 실행됩니다.

```powershell
python .\naver_notice_archiver.py `
  --deduplicate-images "..\..\Notice"
```

GitHub Pages용 HTML과 이미지 Git 저장소를 분리하려면 크롤링과 오프라인 검증을 끝낸 뒤 다음 명령을 실행합니다.

```powershell
python .\prepare_github_pages.py
```

기본값은 `CounterSide_Notice/Notice`를 페이지 아카이브로, 인접한 `CounterSide_Notice_Assets`를 에셋 저장소로 사용합니다. 다른 저장소를 사용하려면 경로와 Raw 기본 URL을 같이 지정합니다.

```powershell
python .\prepare_github_pages.py `
  --archive-dir "..\..\Notice" `
  --assets-dir "..\..\..\CounterSide_Notice_Assets" `
  --assets-base-url "https://raw.githubusercontent.com/USER/REPOSITORY/main"
```

분리 도구는 에셋 복사와 SHA-256 검증을 먼저 완료한 뒤 페이지 아카이브의 로컬 이미지를 제거합니다. `source_body.html`과 `source.json`은 변경하지 않고, 열람용 `index.html`과 `content.html`만 Raw URL을 사용하도록 재생성합니다. 분리된 구조는 다음 명령으로 네트워크 요청 없이 다시 검증할 수 있습니다.

```powershell
python .\prepare_github_pages.py --validate-only
```

### 공식 미디어 웹툰 게시판 생성

먼저 `CounterSide_Comics`에서 게시판 ID `23`, `24`의 메타데이터를 `--metadata-only`로 저장한 다음 페이지 저장소에서 다음 명령을 실행합니다.

```powershell
python .\build_comics_pages.py
```

이 명령은 메인 페이지에 `공식 미디어` 그룹을 추가하고 `가이드 웹툰`, `공식 웹툰` 게시판 및 게시글 HTML을 생성합니다. 웹툰 이미지는 복사하지 않고 다음 GitHub Raw 주소를 직접 사용합니다.

```text
https://raw.githubusercontent.com/terabraincs/CounterSide_Comics/main/KOR/...
```

페이지와 기존 에셋의 연결만 다시 검사할 수도 있습니다.

```powershell
python .\build_comics_pages.py --validate-only
```

### 공식 미디어 에셋만 수집

`공식 미디어 믹스`(ID `26`)와 `일러스트/프로필`(ID `30`)의 메타데이터와 본문 이미지를 먼저 에셋 저장소에 수집합니다.

```powershell
python .\crawl_media_assets.py
```

이미지는 인접한 `CounterSide_Notice_Assets/assets`에 게시판별로 저장하며 SHA-256이 같은 기존 파일은 다시 저장하지 않습니다. 메타데이터는 `CounterSide_Notice_Assets/metadata`에, 페이지 연결 전 전용 메니페스트는 `CounterSide_Notice_Assets/media-manifest.json`에 기록합니다. 중단된 수집은 다음 명령으로 이어갈 수 있습니다.

```powershell
python .\crawl_media_assets.py --resume
```

수집 파일만 다시 검사하려면 다음 명령을 사용합니다.

```powershell
python .\crawl_media_assets.py --validate-only
```

에셋을 GitHub에 올린 뒤 다음 명령으로 두 게시판과 게시글 페이지를 생성합니다. 본문 이미지는 페이지 저장소에 복사하지 않고 `CounterSide_Notice_Assets`의 GitHub Raw 주소를 사용합니다. 공식 미디어 믹스의 YouTube 항목은 저장된 SmartEditor 메타데이터에서 동영상 ID만 복원해 개인정보 강화 주소로 표시합니다.

```powershell
python .\build_media_pages.py
python .\build_media_pages.py --validate-only
```

모든 실행 옵션은 다음 명령으로 확인합니다.

```powershell
python .\naver_notice_archiver.py --help
```

## 페이지 구조

아카이브는 다음 3단계로 열립니다.

```text
전체 게시판 페이지
└─ 각 게시판 페이지
   └─ 게시글 페이지
```

전체 게시판 페이지에는 `공지사항`, `이벤트`, `공식 미디어` 그룹이 표시됩니다. 각 게시판 페이지에는 그 게시판에 속한 글만 나오며 제목·작성자·글 번호 검색을 사용할 수 있습니다. 공지·이벤트·공식 미디어 본문 이미지는 별도 공지 에셋 저장소를 사용하고 웹툰 이미지는 `CounterSide_Comics` 저장소를 사용합니다.

## 저장 구조

```text
Notice/
├─ index.html                     전체 게시판 페이지
├─ manifest.json                 실행 결과와 실패 항목
├─ validation.json               오프라인 재구현 검증 결과
├─ assets/
│  ├─ archive.css                전체 페이지의 공통 스타일
│  ├─ archive.js                 게시판 글 검색 기능
│  └─ images/
│     └─ <SHA-256>.png           해시별 공용 이미지
├─ data/
│  ├─ boards.json                그룹과 게시판 정보
│  ├─ posts.json                 모든 게시글 메타데이터
│  ├─ comics.json                외부 웹툰 게시판 메타데이터
│  ├─ media.json                 외부 공식 미디어 게시판 메타데이터
│  └─ images.json                공용 이미지 해시·참조 메니페스트
└─ boards/
   ├─ 공지사항/
   │  ├─ index.html              공지사항 게시판 페이지
   │  ├─ posts.json              공지사항 게시글 메타데이터
   │  └─ posts/
   │     └─ 게시글 제목/
   │        ├─ index.html        완성형 게시글 페이지
   │        ├─ content.html      로컬 이미지용 본문 HTML
   │        ├─ source_body.html  API 원본 본문 HTML
│        ├─ metadata.json     게시글 정보와 파일 해시
│        └─ source.json       목록·상세 API 원본 응답
   ├─ 업데이트&점검/
   ├─ GM노트/
   ├─ 사내 정책/
   ├─ 고객센터/
   ├─ 이벤트 안내/
   └─ 이벤트 결과/
```

글 폴더명은 게시글 제목을 사용합니다. Windows에서 사용할 수 없는 문자는 `_`로 바뀌며 같은 제목이 중복될 때만 글 번호가 붙습니다. 이미지 순서는 한 장뿐이어도 `metadata.json`에서 항상 `1`부터 기록하고 여러 장이면 `2`, `3` 순서로 번호를 붙입니다. 실제 파일은 `assets/images/<SHA-256>.확장자`에 한 번만 저장하며 같은 이미지를 쓰는 모든 글이 공용 파일을 참조합니다.

## GitHub Pages 에셋 분리 구조

`prepare_github_pages.py`를 실행하면 이미지 저장소는 다음처럼 정리됩니다.

```text
CounterSide_Notice_Assets/
├─ manifest.json
└─ assets/
   ├─ 00-shared/               여러 게시판에서 공용하는 이미지
   ├─ 11-notice/
   ├─ 12-update-maintenance/
   ├─ 13-gm-note/
   ├─ 14-company-policy/
   ├─ 15-customer-center/
   ├─ 16-event-guide/
   └─ 17-event-result/
      └─ <SHA-256 앞 2자리>/
         └─ <SHA-256>.확장자
```

여러 게시판이 같은 이미지를 쓰면 `00-shared`에 한 번만 저장합니다. 각 게시판 폴더는 해시 앞 두 자리로 다시 나누어 한 디렉터리의 파일 수가 커지지 않게 합니다. `manifest.json`은 각 파일의 게시판, 크기, 해시, 참조 횟수와 Raw URL을 기록합니다.

## 저장하는 정보

- 게시판 그룹, 게시판 ID와 게시판 이름
- 게시글 제목, 작성자, 작성일, 수정일, 조회수, 댓글 수와 반응 수
- 네이버 API가 반환한 원본 SmartEditor HTML
- 목록·상세 API 원본 JSON 응답
- 로컬 이미지 경로로 변환한 열람용 HTML
- 본문 이미지 원본과 SHA-256 해시
- API 전체 글 수와 실제 저장 글 수

## 원본 구조 보존 방식

`source_body.html`은 네이버 상세 API가 반환한 SmartEditor HTML을 수정하지 않고 저장합니다. `source.json`에는 목록과 상세 API 응답이 들어 있으므로 나중에 다른 뷰어를 만들 때도 원본 데이터를 다시 사용할 수 있습니다.

열람용 `index.html`과 `content.html`은 SmartEditor의 요소 순서, 클래스, 표, 링크와 인라인 서식을 유지하면서 다음 항목만 바꿉니다.

- 원격 본문 이미지 주소를 `assets/images/<SHA-256>.확장자` 공용 파일의 상대 경로로 변경
- 아카이브에 함께 저장된 다른 게시글 링크를 로컬 글 링크로 변경
- 로컬 파일에서 실행할 필요가 없는 `script` 태그와 이벤트 속성 제거

외부 이미지 원본이 삭제된 경우에는 Internet Archive에서 같은 URL의 보관본을 찾아 복구합니다. 원본 서버와 보관소에 모두 파일이 없으면 이미지 번호를 비워 두지 않고 다음 정보가 표시된 로컬 SVG 자리표시자를 저장합니다.

- 복구할 수 없다는 안내
- 삭제된 원본 이미지 주소
- 원본 및 보관본 요청 오류

이 경우에도 `source_body.html`에는 원래 HTML과 이미지 주소가 수정 없이 남습니다. `manifest.json`의 `complete`는 게시글과 파일 구조의 완성 여부, `media_complete`는 모든 원본 이미지를 실제 이미지로 확보했는지를 나타냅니다.

네이버 전체 서비스 화면과 배포 CSS를 그대로 복사하지는 않습니다. 배포 파일이 변경돼도 열 수 있도록 SmartEditor 클래스에 맞춘 독립적인 로컬 스타일을 제공합니다. 텍스트, 이미지, 표와 일반 링크는 오프라인에서 재구현되며 외부 동영상·오디오가 있으면 검증 결과에 인터넷 연결이 필요하다는 경고가 기록됩니다.

## 자동 검증

크롤링이 끝나면 다음 항목을 자동으로 검사해 `validation.json`에 저장합니다.

- 전체 페이지에서 모든 게시판 페이지로 연결되는지
- 각 게시판 페이지에서 해당 게시글로 연결되는지
- 게시판별 API 전체 글 수와 저장 글 수가 같은지
- 각 글의 HTML, 원본 HTML, JSON과 메타데이터가 모두 있는지
- 모든 본문 이미지가 실제 로컬 파일을 가리키는지
- 모든 화면용 이미지가 `assets/images`의 공용 파일을 사용하는지
- 공용 폴더에 같은 해시의 파일이 여러 개이거나 참조되지 않는 파일이 있는지
- 게시글 폴더에 기존 번호형 이미지 파일이 남아 있는지
- 이미지 파일명이 `1`부터 연속적인지
- 이미지 SHA-256 해시가 메타데이터와 같은지
- 원문과 로컬 본문의 태그·SmartEditor CSS 클래스 순서가 같은지
- 완성형 게시글 페이지에 변환된 본문이 포함됐는지
- 열람용 본문에 실행 가능한 `script` 태그가 남지 않았는지

보관본으로 복구한 이미지 수와 자리표시자 이미지 수는 `validation.json`의 `wayback_images`, `placeholder_images`에 각각 기록됩니다. 자리표시자가 하나라도 남아 있으면 배포 검증은 실패합니다. 또한 원문 `v2_oembed` 수와 안전하게 복원한 YouTube iframe 수, 빈 임베드 영역이 남았는지도 함께 검사합니다.

`"ok": true`이면 저장된 파일만으로 전체 게시판, 게시판별 목록과 일반 게시글 본문을 다시 열 수 있는 상태입니다.

## 이용 시 주의사항

- 공개 콘텐츠만 수집하며 로그인 우회 기능은 없습니다.
- 삭제되었거나 비공개로 바뀐 글은 저장할 수 없습니다.
- 전체 수집은 요청 수가 많으므로 기본적으로 각 요청 사이에 짧게 대기합니다.
- 사이트의 API 또는 SmartEditor 구조가 바뀌면 크롤러 수정이 필요할 수 있습니다.
- 콘텐츠의 저작권과 이용 조건은 원저작자 및 서비스 제공자의 정책을 따릅니다.
