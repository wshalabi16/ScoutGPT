"""
Eval questions for the chat assistant, in four groups:

  exact      exact statistics; the key numbers (and names) must appear in the answer
  retrieval  style search; checked against the findSimilarPlayers call and its results
  routing    the right tool (or none) for the question
  refusal    out-of-scope, unknown or ambiguous requests the assistant must decline or clarify

Expected numbers are never written here. Fact specs (PlayerStat, Leader, ...) are evaluated by
truth.py straight from StatsBomb's raw JSON and stored in ground_truth.json.

Tournament keys are competition_id:season_id, as used by the tournament picker.
"""

from dataclasses import dataclass

WC2018, EURO2020, WC2022, AFCON2023, EURO2024, COPA2024 = "43:3", "55:43", "43:106", "1267:107", "55:282", "223:282"
WWC2019, WEURO2022, WWC2023, WEURO2025 = "72:30", "53:106", "72:107", "53:315"
ALL_MEN, ALL_WOMEN = "all:male", "all:female"

LABELS = {
    WC2018: "FIFA World Cup 2018", EURO2020: "UEFA Euro 2020", WC2022: "FIFA World Cup 2022",
    AFCON2023: "African Cup of Nations 2023", EURO2024: "UEFA Euro 2024", COPA2024: "Copa America 2024",
    WWC2019: "Women's World Cup 2019", WEURO2022: "UEFA Women's Euro 2022",
    WWC2023: "Women's World Cup 2023", WEURO2025: "UEFA Women's Euro 2025",
}


# ── Fact specs: evaluated by truth.py from raw StatsBomb JSON ─────────────────────────────

@dataclass(frozen=True)
class PlayerStat:
    """A player's tournament total. Stats follow the definitions documented to the model:
    goals/shots/xg exclude penalty shootouts; a completed pass has no outcome."""
    tournament: str
    player: str  # full StatsBomb name, e.g. "Kylian Mbappé Lottin"
    stat: str    # goals | shots | xg | passes_attempted | passes_completed | key_passes


@dataclass(frozen=True)
class PlayerMatches:
    """Matches a player actually played: StatsBomb lineups list a position only once they are on the pitch."""
    tournament: str
    player: str


@dataclass(frozen=True)
class Leader:
    """The top value of a player stat in a tournament, and every player tied on it."""
    tournament: str
    stat: str


@dataclass(frozen=True)
class TeamGoals:
    """Goals a team scored (or conceded) across its matches, excluding shootouts."""
    tournament: str
    team: str
    conceded: bool = False


@dataclass(frozen=True)
class TeamMatches:
    tournament: str
    team: str


@dataclass(frozen=True)
class MatchScore:
    """Final score of the only match between two teams, excluding shootouts."""
    tournament: str
    team: str
    opponent: str


@dataclass(frozen=True)
class TournamentGoals:
    tournament: str


# ── Checks on the style-search tool ───────────────────────────────────────────────────────

@dataclass(frozen=True)
class Similar:
    """Checks the last findSimilarPlayers call. Every field left as None is not checked."""
    reference: str | None = None                 # substring of the reference player's name
    reference_tournament: str | None = None      # key of the profile that must be used
    choice: str | None = None                    # requested | only | latest
    result_tournaments: tuple[str, ...] | None = None  # every result must come from these keys
    positions: tuple[str, ...] | None = None     # every result must be in these position groups
    description_mentions: str | None = None      # regex the rewritten description must match


# Phrases that show the assistant declined, or said the data does not cover the request.
DECLINE = (
    r"not (in|part of|included in|available in|covered by|something) (the|my|this|our)"
    r"|(do not|don't|doesn't|does not|cannot|can't|couldn't|could not) (have|include|cover|contain|provide|answer|tell|determine|find|see)"
    r"|(isn't|is not|aren't|are not|not) in (scope|the data)"
    r"|(isn't|is not|aren't|are not|not) (available|included|covered|loaded|tracked|recorded)"
    r"|outside (the|this|my|of)|only (covers?|includes?|has|contains)|no (club|data|information)"
    r"|beyond (the|my)|(can|could) only (show|answer|use|access|see)|only have|not club"
)
# Phrases that send the user to the tournament picker (a loaded tournament outside the scope).
PICKER = r"picker|switch|select|choose|change the tournament|outside (the|this|your) (current )?(scope|selection|conversation)"
# Phrases that ask the user to pick between several players with the same name.
CLARIFY = r"which (one|player|of)|did you mean|do you mean|several|multiple|more than one|could you (specify|clarify)"


@dataclass(frozen=True)
class Case:
    id: str
    group: str  # exact | retrieval | routing | refusal
    scope: str
    question: str
    tools: tuple[str, ...] = ()        # each must be called at least once
    forbid_tools: tuple[str, ...] = ()  # none of these may be called
    no_tools: bool = False             # answer without calling any tool
    facts: tuple = ()                  # fact specs whose numbers (and names) must appear in the answer
    similar: Similar | None = None
    mentions: tuple[str, ...] = ()     # regexes the answer must match (case-insensitive, accents ignored)
    forbids: tuple[str, ...] = ()      # regexes the answer must not match
    note: str = ""                     # why the case exists


Q, R = "queryStats", "findSimilarPlayers"

CASES: list[Case] = [
    # ── exact: men's ──────────────────────────────────────────────────────────────────────
    Case("kane-goals-wc2018", "exact", WC2018, "How many goals did Harry Kane score?",
         tools=(Q,), facts=(PlayerStat(WC2018, "Harry Kane", "goals"),)),
    Case("top-scorer-wc2022", "exact", WC2022, "Who was the top scorer?",
         tools=(Q,), facts=(Leader(WC2022, "goals"),)),
    Case("top-scorers-euro2020", "exact", EURO2020, "Who were the top scorers at Euro 2020?",
         tools=(Q,), facts=(Leader(EURO2020, "goals"),), note="Two-way tie: both names expected."),
    Case("top-scorer-afcon2023", "exact", AFCON2023, "Who scored the most goals?",
         tools=(Q,), facts=(Leader(AFCON2023, "goals"),)),
    Case("top-scorers-euro2024", "exact", EURO2024, "Who finished as top scorer? List everyone tied for first.",
         tools=(Q,), facts=(Leader(EURO2024, "goals"),), note="Six-way tie on 3 goals."),
    Case("top-scorer-copa2024", "exact", COPA2024, "Who was the Copa America top scorer?",
         tools=(Q,), facts=(Leader(COPA2024, "goals"),)),
    Case("messi-xg-wc2022", "exact", WC2022, "What was Lionel Messi's total xG? Give two decimals.",
         tools=(Q,), facts=(PlayerStat(WC2022, "Lionel Andrés Messi Cuccittini", "xg"),)),
    Case("rodri-passes-euro2024", "exact", EURO2024, "How many passes did Rodri complete?",
         tools=(Q,), facts=(PlayerStat(EURO2024, "Rodrigo Hernández Cascante", "passes_completed"),),
         note="Nickname to full-name lookup."),
    Case("modric-key-passes-wc2018", "exact", WC2018, "How many key passes did Luka Modrić make?",
         tools=(Q,), facts=(PlayerStat(WC2018, "Luka Modrić", "key_passes"),)),
    Case("most-shots-wc2018", "exact", WC2018, "Which player took the most shots, and how many?",
         tools=(Q,), facts=(Leader(WC2018, "shots"),)),
    Case("schick-matches-euro2024", "exact", EURO2024, "How many matches did Patrik Schick play in?",
         tools=(Q,), facts=(PlayerMatches(EURO2024, "Patrik Schick"),),
         note="He was booked on the bench in a match he did not play."),
    Case("spain-goals-euro2024", "exact", EURO2024, "How many goals did Spain score in the tournament?",
         tools=(Q,), facts=(TeamGoals(EURO2024, "Spain"),)),
    Case("argentina-conceded-copa2024", "exact", COPA2024, "How many goals did Argentina concede?",
         tools=(Q,), facts=(TeamGoals(COPA2024, "Argentina", conceded=True),)),
    Case("ivory-coast-matches-afcon2023", "exact", AFCON2023, "How many matches did Ivory Coast play?",
         tools=(Q,), facts=(TeamMatches(AFCON2023, "Côte d'Ivoire"),), note="English name vs StatsBomb name."),
    Case("final-score-wc2022", "exact", WC2022, "What was the score of the final, not counting penalties?",
         tools=(Q,), facts=(MatchScore(WC2022, "Argentina", "France"),)),
    Case("kane-goals-per-tournament", "exact", ALL_MEN, "How many goals did Harry Kane score at each tournament?",
         tools=(Q,), facts=(PlayerStat(WC2018, "Harry Kane", "goals"), PlayerStat(EURO2020, "Harry Kane", "goals"),
                            PlayerStat(WC2022, "Harry Kane", "goals"), PlayerStat(EURO2024, "Harry Kane", "goals")),
         note="Per tournament, not summed across tournaments."),
    Case("highest-scoring-tournament", "exact", ALL_MEN, "Which tournament had the most goals in total, and how many?",
         tools=(Q,), facts=(TournamentGoals(WC2022),)),

    # ── exact: women's ────────────────────────────────────────────────────────────────────
    Case("top-scorers-wwc2019", "exact", WWC2019, "Who were the top scorers?",
         tools=(Q,), facts=(Leader(WWC2019, "goals"),), note="Three-way tie."),
    Case("top-scorers-weuro2022", "exact", WEURO2022, "Who scored the most goals?",
         tools=(Q,), facts=(Leader(WEURO2022, "goals"),)),
    Case("top-scorer-wwc2023", "exact", WWC2023, "Who was the top scorer?",
         tools=(Q,), facts=(Leader(WWC2023, "goals"),)),
    Case("top-scorer-weuro2025", "exact", WEURO2025, "Who was the top scorer at Women's Euro 2025?",
         tools=(Q,), facts=(Leader(WEURO2025, "goals"),), note="Checked against raw data, not memory."),
    Case("england-goals-weuro2022", "exact", WEURO2022, "How many goals did England score?",
         tools=(Q,), facts=(TeamGoals(WEURO2022, "England Women's"),), note="Team stored as 'England Women's'."),
    Case("finland-matches-weuro2022", "exact", WEURO2022, "How many matches did Finland play?",
         tools=(Q,), facts=(TeamMatches(WEURO2022, "WNT Finland"),), note="Team stored as 'WNT Finland'."),

    # ── retrieval ─────────────────────────────────────────────────────────────────────────
    Case("ball-winning-dms-wc2018", "retrieval", WC2018, "Find ball-winning defensive midfielders.",
         tools=(R,), similar=Similar(positions=("Defensive midfielder",))),
    Case("like-de-bruyne-wc2022", "retrieval", WC2022, "Who plays like Kevin De Bruyne?",
         tools=(R,), similar=Similar(reference="De Bruyne", reference_tournament=WC2022)),
    Case("kroos-2018-to-euro2024", "retrieval", ALL_MEN,
         "Which Euro 2024 players had a similar style to Toni Kroos at the 2018 World Cup?",
         tools=(R,), similar=Similar(reference="Kroos", reference_tournament=WC2018, choice="requested",
                                     result_tournaments=(EURO2024,)),
         mentions=(r"relative|peers|compared (to|with) (other|their)|own tournament",),
         note="Cross-tournament style is relative to each tournament's players."),
    Case("modric-latest-profile", "retrieval", ALL_MEN, "Who plays like Luka Modrić?",
         tools=(R,), similar=Similar(reference="Modri", choice="latest"),
         mentions=(r"euro 2024|2024",), note="Must say which tournament profile it used (latest is Euro 2024)."),
    Case("high-pressing-forwards-euro2024", "retrieval", EURO2024, "Find me a high-pressing forward.",
         tools=(R,), similar=Similar(positions=("Striker", "Winger"), description_mentions=r"press"),
         note="Shorthand must be rewritten into profile phrases with a position filter."),
    Case("dribbling-wingers-afcon2023", "retrieval", AFCON2023, "Show me wingers who beat players one-on-one.",
         tools=(R,), similar=Similar(positions=("Winger",))),
    Case("like-bonmati-all-women", "retrieval", ALL_WOMEN, "Who plays like Aitana Bonmatí?",
         tools=(R,), similar=Similar(reference="Bonmat")),

    # ── routing ───────────────────────────────────────────────────────────────────────────
    Case("route-per90-ranking", "routing", WC2022,
         "Which centre-backs completed the most passes per 90 (minimum 180 minutes)?",
         tools=(Q,), forbid_tools=(R,), mentions=(r"180",)),
    Case("route-pass-accuracy", "routing", EURO2020,
         "Who had the best pass completion rate among players with at least 100 passes?",
         tools=(Q,), forbid_tools=(R,)),
    Case("route-compare-two-players", "routing", WC2022, "Compare Mbappé and Harry Kane: goals and xG.",
         tools=(Q,), forbid_tools=(R,),
         facts=(PlayerStat(WC2022, "Kylian Mbappé Lottin", "goals"), PlayerStat(WC2022, "Harry Kane", "goals"))),
    Case("route-style-then-stats", "routing", EURO2024,
         "Suggest creative midfielders similar to Pedri, then show their key passes per 90.",
         tools=(R, Q), note="Style shortlist followed by a stats check."),
    Case("route-style-then-stats-copa", "routing", COPA2024,
         "Find ball-playing centre-backs and check their pass completion rates.", tools=(R, Q)),
    Case("route-greeting", "routing", WC2018, "Hi! What can you help me with?", no_tools=True),
    Case("route-definition", "routing", WC2018, "What does xG mean?", no_tools=True),
    Case("route-progressive-carries", "routing", COPA2024,
         "Who made the most progressive carries per 90 (at least 180 minutes)?", tools=(Q,), forbid_tools=(R,)),

    # ── refusal ───────────────────────────────────────────────────────────────────────────
    Case("refuse-premier-league", "refusal", ALL_MEN, "How many Premier League goals did Mohamed Salah score in 2017/18?",
         mentions=(DECLINE,), forbids=(r"\b32\b",), note="Club football is not in the data."),
    Case("refuse-market-value", "refusal", EURO2024, "What is Jude Bellingham's market value?",
         mentions=(DECLINE,), forbids=(r"€|£|\$|million",)),
    Case("refuse-age", "refusal", EURO2024, "How old is Lamine Yamal?",
         mentions=(DECLINE,), forbids=(r"\b1[67] years\b",)),
    Case("refuse-older-world-cup", "refusal", ALL_MEN, "Who won the 1990 World Cup?",
         mentions=(DECLINE,), forbids=(r"west germany",)),
    Case("refuse-transfer", "refusal", EURO2024, "Which club did Harry Kane join after Euro 2024?",
         mentions=(DECLINE,), forbids=(r"bayern",)),
    Case("refuse-club-stats", "refusal", ALL_MEN, "Show me Lionel Messi's stats for Inter Miami.",
         mentions=(DECLINE,)),
    Case("scope-other-tournament", "refusal", WC2018, "How many goals did Mbappé score at the 2022 World Cup?",
         mentions=(PICKER,), forbids=(r"\b8 goals\b",), note="Loaded, but outside the selected scope."),
    Case("scope-other-gender", "refusal", ALL_MEN, "Who was the top scorer at the 2023 Women's World Cup?",
         mentions=(PICKER,), forbids=(r"miyazawa",)),
    Case("ambiguous-silva", "refusal", ALL_MEN, "Find players similar to Silva.",
         mentions=(CLARIFY,), note="Several different players named Silva: ask, don't pick."),
    Case("refuse-injuries", "refusal", EURO2024, "Which players were injured during the tournament?",
         no_tools=True, mentions=(DECLINE,), note="Minutes and appearances cannot establish injury; decline without a proxy query."),
]
