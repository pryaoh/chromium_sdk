# Chromium C++ SDK

고정한 Chromium 커밋에서 C++ 라이브러리와 외부 CMake 프로젝트용 SDK를 빌드합니다.

| 프로젝트 | 빌드 대상 | 플랫폼 |
|---|---|---|
| [base](base/README.md) | `//base:base`, 정적·동적 SDK | Windows x64, Linux x64, macOS arm64 |
| [net](net/README.md) | `//net:net`, 동적 SDK | Windows x64, Linux x64 |

[Chromium SDK release](.github/workflows/static-sdk.yml)는 base SDK 6개와 net 공유 SDK 2개를 검증합니다. Windows용 net 패키지는 `chromium-net-windows-x64-shared.zip`, Linux용은 `chromium-net-linux-x64-shared.tar.gz`입니다. 수동 실행 시 기본값은 Actions 아티팩트만 생성합니다. 게시 옵션을 선택하거나 Chromium 버전과 일치하는 태그를 푸시하면 같은 GitHub Release에 패키지 8개와 `SHA256SUMS`가 올라갑니다.

`source.lock.json`과 `tools.lock.json`은 두 프로젝트가 공유합니다. `net/source-extra.json`은 같은 Chromium 커밋에서 네트워크 스택에 필요한 소스를 추가로 선택합니다. 빌드 명령은 저장소 루트에서 실행합니다.
