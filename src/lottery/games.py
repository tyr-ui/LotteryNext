from dataclasses import dataclass

@dataclass(frozen=True)
class Game:
    key: str
    label: str
    csv_path: str
    prefix: str
    width: int
    maximum: int | None = None
    bonus_count: int = 0
    draw_weekdays: tuple[int, ...] = (0, 1, 2, 3, 4)

GAMES = {
    "loto6": Game("loto6", "ロト6", "/retail/takarakuji/loto/loto6/csv/loto6.csv", "2", 6, 43, 1, (0, 3)),
    "loto7": Game("loto7", "ロト7", "/retail/takarakuji/loto/loto7/csv/loto7.csv", "3", 7, 37, 2, (4,)),
    "miniloto": Game("miniloto", "ミニロト", "/retail/takarakuji/loto/miniloto/csv/miniloto.csv", "1", 5, 31, 1, (1,)),
    "numbers3": Game("numbers3", "ナンバーズ3", "/retail/takarakuji/numbers/csv/numbers.csv", "0", 3),
    "numbers4": Game("numbers4", "ナンバーズ4", "/retail/takarakuji/numbers/csv/numbers.csv", "0", 4),
}
BASE_URL = "https://www.mizuhobank.co.jp"
