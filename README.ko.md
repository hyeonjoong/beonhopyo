# beonhopyo (번호표)

한 컴퓨터에서 동시에 일하는 에이전트들이 포트, 테스트 DB, 시뮬레이터처럼 하나뿐인 것을 차례대로 쓰게 하는 번호표입니다.

에이전트 여럿을 함께 돌리면 하나뿐인 것을 두고 부딪칩니다. 여러 회사의 코딩 에이전트를 한 컨테이너에서 돌린 2026년 프리프린트에서 Claude 모델은 63회 중 19회 자원을 차지하지 못했습니다([doi 10.20944/preprints202612.2000](https://doi.org/10.20944/preprints202612.2000.v1), 초록). 이때 나오는 "address already in use" 같은 오류는 프로그램이 고장 난 것처럼 보입니다.

은행 번호표처럼 번호를 뽑고, 차례를 기다리고, 쓰고, 돌려줍니다.

## 시작하기

```bash
pip install git+https://github.com/hyeonjoong/beonhopyo
```

명령 앞에 붙입니다.

```bash
beonhopyo run --need testdb --need port:3000-3010 -- npm test
```

테스트 DB와 포트 하나가 모두 빌 때까지 기다렸다가 실행하고, 끝나면 돌려줍니다. 받은 포트는 `BEONHOPYO_PORT` 환경 변수에 있습니다. 포트를 여럿 요청하면 `3000,3001`처럼 이어서 들어 있고, `BEONHOPYO_PORT_1`, `BEONHOPYO_PORT_2`에 하나씩 나뉘어 있습니다. `beonhopyo status`로 누가 무엇을 쓰고 누가 기다리는지 봅니다.

CLAUDE.md나 AGENTS.md에 한 줄만 적어 두면 됩니다.

```
이 컴퓨터에서 다른 에이전트도 일한다. 테스트는 이렇게 실행할 것: beonhopyo run --need testdb -- npm test
```

`testdb` 같은 이름과 포트는 선언 없이 씁니다. 시뮬레이터 3대, 메모리 12GB, 분당 60회 같은 것은 `beonhopyo.toml`에 적습니다. [예시 파일](https://github.com/hyeonjoong/beonhopyo/blob/main/examples/beonhopyo.toml)을 참고하세요. 같은 이름은 컴퓨터 전체에서 같은 것을 뜻하므로, 프로젝트마다 DB가 따로 있으면 `shop/testdb`처럼 나눕니다. 이런 이름은 파일에서 따옴표로 감쌉니다: `[pool."shop/testdb"]`.

## 명령 하나로 감쌀 수 없을 때

```bash
beonhopyo take --need simulator --as reviewer --for 20m
```

번호와 받은 것을 알려 줍니다. 다 쓰면 `beonhopyo give 12`, 시간이 더 필요하면 `beonhopyo keep 12 --for 20m`입니다. 90초 안에 차례가 오지 않으면 종료 코드 75로 끝나고 자리는 유지되며, `beonhopyo wait 12`로 이어서 기다립니다. 셸이 없는 에이전트는 MCP로 같은 일을 합니다. `pip install "beonhopyo[mcp] @ git+https://github.com/hyeonjoong/beonhopyo"`로 설치하고 `claude mcp add beonhopyo -- beonhopyo serve`로 등록합니다.

## 지키는 것

- 필요한 것을 한꺼번에 모두 받거나, 아직 아무것도 받지 않습니다. 그래서 서로 물고 기다리는 일이 없습니다.
- 번호 순서대로 줍니다. 뒤 번호는 앞 번호가 기다리는 것을 건드리지 않을 때만 먼저 갑니다.
- 포트는 실제로 열어 보고 비어 있을 때만 줍니다.
- 프로세스 번호와 시작 시각을 함께 기억해, 강제 종료된 뒤에도 정확히 회수합니다.

## 시험 결과

macOS에서 테스트 76개를 통과했습니다. 따로 40초 동안 명령 655개를 경쟁시키고 그중 172개를 강제 종료했을 때 같은 것이 두 번 나간 일은 없었습니다. Claude Haiku 5개를 동시에 돌린 시험에서는 그냥 실행했을 때 3개만 통과를 보고했고(검사 9회 중 6회 실패), 번호표로 실행했을 때 5개 모두 통과했습니다(5회 중 실패 0회). 조건마다 한 번씩이고, 번호표 쪽에는 무엇이 필요한지도 알려 주었으므로 효과 크기를 잰 것은 아닙니다.

## 한계

- 약속일 뿐 울타리가 아닙니다. 번호표를 뽑지 않는 프로그램은 막지 못합니다.
- 메모리는 세기만 하고 실제 사용량을 재거나 제한하지 않습니다.
- 명령이 끝난 뒤 남은 백그라운드 프로세스는 포트를 쓸 때만 알아챕니다.
- `take`의 시간이 다 되면 아직 쓰고 있어도 다음 차례로 넘어갑니다. 시간은 컴퓨터가 잠든 동안에도 흐릅니다. `run`의 표에는 시간 제한이 없습니다.
- 한 `run` 안에서 시작된 명령들은 같은 표를 함께 쓰며, 서로는 나뉘지 않습니다.
- 한 컴퓨터, 한 사용자용입니다.

[기획서](https://github.com/hyeonjoong/beonhopyo/blob/main/docs/planning.ko.md) | [English](https://github.com/hyeonjoong/beonhopyo/blob/main/README.md) | MIT 라이선스
