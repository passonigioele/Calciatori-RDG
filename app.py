import io
import os

import numpy as np
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
from plotly.subplots import make_subplots
import streamlit as st
import matplotlib.pyplot as plt
from st_aggrid import AgGrid, GridOptionsBuilder

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
DATA_FILE = "CALCIATORI_RDG.xlsx"
SEASON_2026 = (pd.Timestamp("2025-11-13"), pd.Timestamp("2026-11-12"))  # start, end (inclusive)
SEASON_2027 = (pd.Timestamp("2026-11-19"), pd.Timestamp("2027-11-18"))
MIN_GAMES_SERIAL = 5  # "Serial Winners / Losers" need MORE than this many games
MIN_GAMES_RATING = 5  # "Best Performers" needs MORE than this many games

st.set_page_config(page_title="Calciatori di Reading", layout="wide")
st.title("CALCIATORI DI READING")


# ---------------------------------------------------------------------------
# Data loading
# ---------------------------------------------------------------------------
@st.cache_data
def load_data(path, mtime):
    """`mtime` is only here so the cache refreshes when the Excel file changes."""
    df = pd.read_excel(path, sheet_name="Team Lineups", engine="openpyxl")
    df["Date"] = pd.to_datetime(df["Date"])

    # A row with no Result is a placeholder (e.g. a player who switched teams mid-match
    # and is listed on both sides). The real row is the one with a Result, so drop the rest.
    df = df[df["Result"].notna()].copy()

    # MVP is recorded once per match (a player name) in the "Matches" sheet.
    matches = pd.read_excel(path, sheet_name="Matches", engine="openpyxl")
    matches["Date"] = pd.to_datetime(matches["Date"])
    matches["MVP"] = matches["MVP"].astype(str).str.strip()

    # Positions: "Players" sheet, column "Position". A cell can hold several, e.g. "Defender, Midfielder".
    # Blank = unknown. Anything that is not Defender / Midfielder / Forward is reported, not guessed.
    players = pd.read_excel(path, sheet_name="Players", engine="openpyxl")
    positions, unknown = {}, set()
    for name, cell in zip(players["Player Name"], players["Position"]):
        roles = []
        if pd.notna(cell):
            for part in str(cell).split(","):
                role = part.strip().title()
                if role in ROLES:
                    roles.append(role)
                elif role:
                    unknown.add(role)
        positions[name] = tuple(dict.fromkeys(roles))
    return df, matches, positions, sorted(unknown)


ROLES = ["Defender", "Midfielder", "Forward"]
lineups_df, matches_df, positions_map, unknown_positions = load_data(DATA_FILE, os.path.getmtime(DATA_FILE))

last_update = lineups_df["Date"].max().strftime("%d %B %Y")
st.caption(f"Data collected since 13 November 2025 · Last update: {last_update}")


# st.fragment (Streamlit 1.37+) makes widgets inside a function rerun only that function,
# not the whole page. On older versions this quietly does nothing.
fragment = getattr(st, "fragment", lambda f: f)


# ---------------------------------------------------------------------------
# Stats helpers
# ---------------------------------------------------------------------------
def to_count(series):
    """Numeric counts; blanks and free-text notes (e.g. comments in 'Own Goals') count as 0."""
    return pd.to_numeric(series, errors="coerce").fillna(0)


def prepare_matches(df):
    """One row per player per match, with opponent score, result and clean numeric columns."""
    df = df.copy()
    df["Opp Score"] = df["Team Conceded"]

    df["Win"] = (df["Team Score"] > df["Opp Score"]).astype(int)
    df["Loss"] = (df["Team Score"] < df["Opp Score"]).astype(int)
    df["Draw"] = (df["Team Score"] == df["Opp Score"]).astype(int)
    df["Goal Diff"] = df["Team Score"] - df["Opp Score"]

    df["Goals Scored"] = df["Goals Scored"].fillna(0)
    df["Assists"] = df["Assists"].fillna(0)
    df["Own Goals"] = to_count(df["Own Goals"])
    df["Evaluation"] = pd.to_numeric(df["Evaluation"], errors="coerce")  # blanks stay NaN (not rated)
    return df


def compute_player_stats(df, mvp_names):
    """Leaderboard table (one row per player) for the matches in `df`.
    `mvp_names` = the MVP name of each match in the same period (from the Matches sheet)."""
    df = prepare_matches(df)
    g = df.groupby("Player Name")
    stats = pd.DataFrame({
        "Match Played": g.size(),
        "Games Won": g["Win"].sum(),
        "Games Drew": g["Draw"].sum(),
        "Games Lost": g["Loss"].sum(),
        "Goal Difference": g["Goal Diff"].sum(),
        "Goal Scored": g["Goals Scored"].sum(),
        "Assists": g["Assists"].sum(),
        "Own Goals": g["Own Goals"].sum(),
        "Average Rating": g["Evaluation"].mean().round(2),  # ignores matches with no rating
        "Rated Games": g["Evaluation"].count(),  # games where the player has a rating
    })
    stats["% Win"] = (stats["Games Won"] / stats["Match Played"]).round(2)
    stats["% Lost"] = (stats["Games Lost"] / stats["Match Played"]).round(2)
    stats["Goal/Game"] = (stats["Goal Scored"] / stats["Match Played"]).round(2)
    stats = stats.reset_index()
    stats["MVP"] = stats["Player Name"].map(mvp_names.value_counts()).fillna(0).astype(int)

    for col in ["Goal Difference", "Goal Scored", "Assists", "MVP", "Own Goals"]:
        if (stats[col] % 1 == 0).all():
            stats[col] = stats[col].astype(int)

    columns = ["Player Name", "Match Played", "Games Won", "Games Drew", "Games Lost",
               "% Win", "% Lost", "Goal Difference", "Goal Scored", "Assists",
               "Goal/Game", "MVP", "Own Goals", "Average Rating", "Rated Games"]
    return stats[columns]


def compute_pairings(df):
    """Square matrix: times each pair of players were on the same team.
    The diagonal is the number of games each player played."""
    m = df.assign(v=1).pivot_table(
        index=["Match ID", "Team (A/B)"], columns="Player Name",
        values="v", aggfunc="max", fill_value=0,
    )
    co = m.T.dot(m)
    order = np.argsort(-np.diag(co.values), kind="stable")
    return co.iloc[order, order]


# ---------------------------------------------------------------------------
# Rendering helpers
# ---------------------------------------------------------------------------
def render_table(df, key, height=180, leaderboard=False):
    # Position in the ranking (1 = first row), shown as the left-most column
    df = df.reset_index(drop=True)
    df.insert(0, "#", np.arange(1, len(df) + 1))

    gb = GridOptionsBuilder.from_dataframe(df)
    gb.configure_default_column(editable=False, sortable=True, filter=leaderboard)
    if leaderboard:
        gb.configure_pagination(enabled=True)
    gb.configure_grid_options(domLayout="normal", suppressHorizontalScroll=False)
    for col in df.columns:
        if col == "#":
            gb.configure_column(col, width=70, minWidth=70, maxWidth=70, cellStyle={"textAlign": "center"})
        elif col == "Player Name":
            gb.configure_column(col, minWidth=150, cellStyle={"textAlign": "left"})
        else:
            gb.configure_column(col, minWidth=120, cellStyle={"textAlign": "center"})
    opts = gb.build()
    opts["suppressAutoSize"] = True
    opts["suppressSizeToFit"] = True
    AgGrid(
        df,
        gridOptions=opts,
        enable_enterprise_modules=False,
        height=height,
        fit_columns_on_grid_load=False,
        key=key,
    )


def render_top5(stats, key, title, caption, sort_col, cols, min_games=0, rename=None):
    st.subheader(title)
    st.caption(caption)
    pool = stats[(stats["Match Played"] > min_games) & stats[sort_col].notna()]
    if pool.empty:
        st.info("Not enough games yet.")
        return
    top = pool.sort_values(by=sort_col, ascending=False).head(5)[cols]
    if rename:
        top = top.rename(columns=rename)
    render_table(top, key=key)


@fragment
def render_trends(period_df, key):
    st.subheader("Trends Over Time")
    st.caption("Pick a stat and one or more players to see match-by-match progression")

    progress_df = prepare_matches(period_df)
    progress_df = progress_df.sort_values(["Player Name", "Date", "Match ID"])
    progress_df["Match Played"] = 1
    grp = progress_df.groupby("Player Name", group_keys=False)
    progress_df["Match Played"] = grp["Match Played"].cumsum()
    progress_df["Cumulative Goal Scored"] = grp["Goals Scored"].cumsum()
    progress_df["Cumulative Assists"] = grp["Assists"].cumsum()
    progress_df["Cumulative Wins"] = grp["Win"].cumsum()
    progress_df["Cumulative Losses"] = grp["Loss"].cumsum()

    options = {
        "Match played": "Match Played",
        "Goal scored": "Goals Scored",
        "Assists": "Assists",
        "Cumulative goal scored": "Cumulative Goal Scored",
        "Cumulative assists": "Cumulative Assists",
        "Cumulative wins": "Cumulative Wins",
        "Cumulative losses": "Cumulative Losses",
    }

    col_metric, col_players = st.columns([1, 2])
    with col_metric:
        metric_label = st.selectbox("Stat (Y axis)", list(options.keys()), index=3, key=f"{key}_metric")
        metric_col = options[metric_label]

    all_players = sorted(progress_df["Player Name"].dropna().unique())
    default_players = (
        progress_df.groupby("Player Name")["Cumulative Goal Scored"].max()
        .sort_values(ascending=False).head(8).index.tolist()
    )
    with col_players:
        chosen = st.multiselect("Players", all_players, default=default_players, key=f"{key}_players")

    if not chosen:
        st.info("Select at least one player to plot.")
        return

    plot_df = progress_df[progress_df["Player Name"].isin(chosen)]
    fig = px.line(
        plot_df, x="Date", y=metric_col, color="Player Name", markers=True,
        labels={"Date": "Match date", metric_col: metric_label, "Player Name": "Player"},
    )
    fig.update_layout(
        legend_title_text="Player", hovermode="x unified",
        margin=dict(l=10, r=10, t=20, b=10), height=480,
    )
    st.plotly_chart(fig, use_container_width=True, key=f"{key}_trend_chart")


@st.cache_data(show_spinner="Drawing heatmap...")
def heatmap_png(pairs):
    """Render the pairing matrix once to a PNG. Cached, because drawing ~2,600 labels on a huge
    figure is the slowest thing in the app and the result only changes when the data does."""
    n = len(pairs)
    vmax = max(1, int(pairs.values.max()))
    fig_size = max(6, n * 0.7)

    fig, ax = plt.subplots(figsize=(fig_size, fig_size))
    cax = ax.imshow(pairs.values, aspect="auto", cmap="magma_r", vmin=0, vmax=vmax)
    fig.colorbar(cax)

    ax.set_xticks(range(n))
    ax.set_yticks(range(n))
    ax.set_xticklabels(pairs.columns, fontsize=15, fontweight="bold", rotation=90)
    ax.set_yticklabels(pairs.index, fontsize=15, fontweight="bold")
    ax.tick_params(top=True, bottom=True, labeltop=True, labelbottom=True)

    for i in range(n):
        for j in range(n):
            value = pairs.iloc[i, j]
            ax.text(j, i, f"{int(value)}", ha="center", va="center",
                    color="white" if value > 0.5 * vmax else "black",
                    fontsize=15, fontweight="bold")

    ax.set_title("Player Pairings")
    plt.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=72)
    plt.close(fig)
    return buf.getvalue()


def render_heatmap(period_df):
    st.subheader("Player Pairing Heatmap")
    st.caption("Number of times each player played with each other player (same team). "
               "The diagonal shows the number of games played by each player, for reference.")
    st.image(heatmap_png(compute_pairings(period_df)), use_container_width=True)


def render_period(period_df, key, subtitle=None, show_best_performers=True):
    if subtitle:
        st.caption(subtitle)
    if period_df.empty:
        st.info("No matches played in this period yet.")
        return

    period_mvps = matches_df.loc[matches_df["Match ID"].isin(period_df["Match ID"]), "MVP"]
    stats = compute_player_stats(period_df, period_mvps)

    # General leaderboard
    st.subheader("General Leaderboard")
    st.caption("Sorted by Games Won, Games Drew, MVP, and Goal Scored. "
               "Only players with one or more games played in this period are visible. "
               "Average Rating is the mean of the ratings given to the player (blank if never rated).")
    leaderboard = stats.drop(columns="Rated Games").sort_values(
        by=["Games Won", "Games Drew", "MVP", "Goal Scored"], ascending=False
    )
    render_table(leaderboard, key=f"{key}_leaderboard", height=400, leaderboard=True)

    render_top5(stats, f"{key}_vet", "Veterani",
                "Top 5 players by number of matches played",
                "Match Played", ["Player Name", "Match Played"])
    render_top5(stats, f"{key}_goals", "Capocannonieri",
                "Top 5 players by number of goals scored",
                "Goal Scored", ["Player Name", "Goal Scored", "Goal/Game"])
    if show_best_performers:
        rated = lineups_df.loc[lineups_df["Evaluation"].notna(), "Date"]
        since = f"; ratings recorded since {fmt(rated.min())}" if not rated.empty else ""
        render_top5(stats, f"{key}_rating", "Best Performers",
                    f"Top 5 players by average rating. Match Played counts only the games where the player "
                    f"was rated. Only players with more than {MIN_GAMES_RATING} games played overall "
                    f"are included{since}",
                    "Average Rating", ["Player Name", "Average Rating", "Rated Games"],
                    min_games=MIN_GAMES_RATING, rename={"Rated Games": "Match Played"})
    render_top5(stats, f"{key}_assists", "Fantasisti",
                "Top 5 players by number of assists",
                "Assists", ["Player Name", "Assists"])
    render_top5(stats, f"{key}_mvp", "MVP",
                "Top 5 players by number of MVP awards",
                "MVP", ["Player Name", "MVP"])
    render_top5(stats, f"{key}_win", "Serial Winners",
                f"Top 5 players by ratio of games won (only players with more than {MIN_GAMES_SERIAL} games played)",
                "% Win", ["Player Name", "% Win", "Games Won"], min_games=MIN_GAMES_SERIAL)
    render_top5(stats, f"{key}_lost", "Serial Losers",
                f"Top 5 players by ratio of games lost (only players with more than {MIN_GAMES_SERIAL} games played)",
                "% Lost", ["Player Name", "% Lost", "Games Lost"], min_games=MIN_GAMES_SERIAL)
    render_top5(stats, f"{key}_og", "Il Re dell'Autogol",
                "Top 5 players by number of own goals",
                "Own Goals", ["Player Name", "Own Goals"])

    render_trends(period_df, key)
    render_heatmap(period_df)


# ---------------------------------------------------------------------------
# Team generator
# ---------------------------------------------------------------------------
TEAM_COUNTS = [2, 4]
MIN_PER_TEAM = 2      # need at least this many players per team to generate
REFERENCE_GAMES = 5   # "average" and "spread" are measured on players with at least this many games
SHRINK_GAMES = 8      # a player with N games counts N/(N+8) of their stats; the rest is "average"
IMPACT_ALPHA = 3      # ridge strength for Player Impact: higher = players with few games stay closer to 0
IMPACT_EXTRA_SHRINK = 12  # few-games penalty: a player with G games keeps G/(G+12) of their rating (2 games = 14%, 8 games = 40%, 30 games = 71%). Higher = harsher
MVP_GOALS_PER_AWARD = 0.6  # how much each MVP award adds to Impact (goals/match). 0 = ignore MVPs; 0.2 = gentle; 0.5 = strong (hurts match prediction a little); 0.8 = dominant
MVP_FIRST_AWARD = 0.8      # the 1st MVP award counts only this much of a full award (could be coincidence); later ones count fully
MVP_CAP = 6                # awards beyond this many add nothing more
POSITION_NORMALISE = True   # goals/assists compared with players of the same position (False = everyone together)
ASSISTS_WEIGHT = 0.2       # assists per game: same idea as GOALS_WEIGHT. 0 = ignore
GOALS_WEIGHT = 0.3         # goals scored per game: Impact bonus (goals/match) for each standard deviation above the average regular. 0 = ignore
# Manual adjustments in Strength points (+ stronger, - weaker), applied after everything else. For things the data
# cannot show. Edison: always placed with the strongest players to balance teams, so his results flatter him
# (his average teammate is the strongest of any regular). -14 puts him below every player who has an MVP award.
MANUAL_ADJUSTMENT = {}   # e.g. {"Edison": -14.0}. Edison's -14 was removed on request
OFF_ALPHA = 4             # ridge strength for the attack ratings (used only to pick a multi-position player's best role)
DEF_ALPHA = 6             # ridge strength for the defence ratings (same)
IMPACT_CLIP = 5       # a match counts as at most +-5 goals, so one 13-2 blowout cannot dominate
BALANCE_TOLERANCE = 2.0  # splits within this of the best one are treated as equally good (then picked at random)


@st.cache_data(show_spinner=False)
def player_impact(lineups):
    """Player Impact = adjusted plus-minus, in goals per match.

    Every match is one equation: (team A goal difference) = sum of Impact of A's players
    minus sum of Impact of B's players. Solving all 69 matches together (ridge regression) credits a
    player for how much their team beats the opponents *given who else was on the pitch*, so a
    player who only ever plays with strong teammates is not flattered. Ridge pulls players with
    few games towards 0 (average) automatically. Positive = their team does better with them."""
    d = lineups[["Match ID", "Team (A/B)", "Player Name", "Team Score", "Team Conceded"]]
    side = np.where(d["Team (A/B)"] == "A", 1, -1)
    X = pd.pivot_table(d.assign(v=side), index="Match ID", columns="Player Name",
                       values="v", aggfunc="sum", fill_value=0)
    a_rows = d[d["Team (A/B)"] == "A"].groupby("Match ID").first()
    y = (a_rows["Team Score"] - a_rows["Team Conceded"]).reindex(X.index).clip(-IMPACT_CLIP, IMPACT_CLIP).values
    size_diff = X.sum(axis=1).values          # a team with an extra player has an edge (almost always 0)
    A = np.column_stack([X.values, size_diff])
    penalty = np.diag([IMPACT_ALPHA] * X.shape[1] + [1e-6])
    beta = np.linalg.solve(A.T @ A + penalty, A.T @ y)
    games = (X != 0).sum(axis=0).values
    impact = beta[:-1] * games / (games + IMPACT_EXTRA_SHRINK)
    return pd.Series(impact, index=X.columns, name="Impact")


def build_ratings(stats, impact, positions=None):
    """Strength (average regular ~50, spread ~10) from Player Impact, plus an Attack score
    (goals and assists per game) used as a secondary balance."""
    s = stats.copy()
    n = s["Match Played"]
    ref = n >= REFERENCE_GAMES
    if ref.sum() < 5:
        ref = n > 0

    def z(x):
        sd = x[ref].std(ddof=0)
        return ((x - x[ref].mean()) / (sd if sd > 0 else 1)).clip(-3, 3)

    def scale(x):
        sd = x[ref].std(ddof=0)
        return 50 + 10 * (x - x[ref].mean()) / (sd if sd > 0 else 1)

    names = s["Player Name"]

    def z_by_position(x):
        """z-score of x against regulars of the same listed position (a multi-position player: average over his
        positions). Players with no position, or a position with fewer than 3 regulars, use everyone as reference."""
        overall = z(x)
        if not positions or not POSITION_NORMALISE:
            return overall
        per_role = {}
        for role in ROLES:
            in_role = names.map(lambda p: role in positions.get(p, ()))
            pool = x[ref & in_role]
            if len(pool) >= 3:
                sd = pool.std(ddof=0)
                per_role[role] = ((x - pool.mean()) / (sd if sd > 0 else 1)).clip(-3, 3)
        out = overall.copy()
        for i in x.index:
            zs = [per_role[r][i] for r in positions.get(names[i], ()) if r in per_role]
            if zs:
                out[i] = sum(zs) / len(zs)
        return out

    shrink = n / (n + SHRINK_GAMES)
    attack = 0.6 * z(s["Goal Scored"] / n) * shrink + 0.4 * z(s["Assists"] / n) * shrink
    imp = s["Player Name"].map(impact).fillna(0.0)

    # MVP bonus: one award barely counts, repeated awards count a lot (capped).
    awards = s["MVP"].astype(float)
    effective = np.where(awards >= 1, MVP_FIRST_AWARD + np.minimum(awards - 1, MVP_CAP - 1), 0.0)
    trust = n / (n + IMPACT_EXTRA_SHRINK)  # same few-games penalty, applied to the MVP bonus too
    imp_total = imp + MVP_GOALS_PER_AWARD * effective * trust + GOALS_WEIGHT * z_by_position(s["Goal Scored"] / n) * trust
    imp_total = imp_total + ASSISTS_WEIGHT * z_by_position(s["Assists"] / n) * trust

    out = pd.DataFrame({
        "Player Name": s["Player Name"],
        "Strength": scale(imp_total).round(1),
        "Impact": imp.round(2),
        "MVP": s["MVP"],
        "Attack": scale(attack).round(1),
        "Matches": n,
        "Win %": ((s["Games Won"] / n) * 100).round(0).astype(int),
    })
    out = out.set_index("Player Name")
    for name, adj in MANUAL_ADJUSTMENT.items():
        if name in out.index:
            out.loc[name, "Strength"] = round(out.loc[name, "Strength"] + adj, 1)
    return out


@st.cache_data(show_spinner=False)
def player_off_def(lineups):
    """Attack and defence ratings from match results, in goals per match, adjusted for teammates and opponents.

    Every (match, team) is one equation: goals scored by the team = sum of the Attack of its players
    minus sum of the Defence of the opposing players (+ a constant). Solved with ridge regression, so a
    defender is credited for the goals his side did NOT concede given who they played against, and a forward for the
    goals the side did score given who defended against them."""
    d = lineups[["Match ID", "Team (A/B)", "Player Name", "Team Score"]]
    names = sorted(d["Player Name"].unique())
    idx = {p: i for i, p in enumerate(names)}
    teams = {k: (list(g["Player Name"]), g["Team Score"].iloc[0]) for k, g in d.groupby(["Match ID", "Team (A/B)"])}
    n = len(names)
    Xo = np.zeros((len(teams), n))
    Xd = np.zeros((len(teams), n))
    y = np.zeros(len(teams))
    for r, ((m, side), (own, goals)) in enumerate(teams.items()):
        for p in own:
            Xo[r, idx[p]] = 1
        for p in teams.get((m, "B" if side == "A" else "A"), ([], 0))[0]:
            Xd[r, idx[p]] = -1
        y[r] = goals
    A = np.column_stack([Xo, Xd, np.ones(len(teams))])
    penalty = np.diag([OFF_ALPHA] * n + [DEF_ALPHA] * n + [0])
    beta = np.linalg.solve(A.T @ A + penalty, A.T @ y)
    return pd.DataFrame({"Off": beta[:n], "Def": beta[n:2 * n]}, index=names)


def assign_positions(ratings, stats, off_def, positions):
    """Puts every player in ONE position.

    A player listed in one position is placed there. A player listed in several is placed in the one where his own
    rating is highest (Forward: goals per game + Attack; Midfielder: assists per game + overall Impact;
    Defender: Defence + overall Impact, all on the same 50 / 10 scale). No position listed = '-'."""
    r = ratings.copy()
    n = r["Matches"]
    ref = n >= REFERENCE_GAMES
    if ref.sum() < 5:
        ref = n > 0
    f = n / (n + IMPACT_EXTRA_SHRINK)
    st_ = stats.set_index("Player Name").reindex(r.index)

    def z(x):
        sd = x[ref].std(ddof=0)
        return ((x - x[ref].mean()) / (sd if sd > 0 else 1)).clip(-3, 3)

    od = off_def.reindex(r.index).fillna(0.0)
    r["Forward"] = 0.6 * z(st_["Goal Scored"] / n) * f + 0.4 * z(od["Off"]) * f
    r["Midfielder"] = 0.5 * z(st_["Assists"] / n) * f + 0.5 * z(r["Impact"])
    r["Defender"] = 0.75 * z(od["Def"]) * f + 0.25 * z(r["Impact"])
    for c in ROLES:   # same 50 / 10 scale for the three roles, so they can be compared
        sd = r[c][ref].std(ddof=0)
        r[c] = (50 + 10 * (r[c] - r[c][ref].mean()) / (sd if sd > 0 else 1)).round(1)

    listed = {p: positions.get(p, ()) for p in r.index}
    best = {p: (max(listed[p], key=lambda x: r.loc[p, x]) if listed[p] else None) for p in r.index}
    r["Listed"] = ["/".join(x[:1] for x in listed[p]) or "-" for p in r.index]
    r["Position"] = [best[p][0] if best[p] else "-" for p in r.index]
    return r


# Slots for people who turn up with no stats: name -> position (None = no position). They get the average Strength.
NEW_PLAYERS = {
    "New defender 1": "Defender", "New defender 2": "Defender",
    "New midfielder 1": "Midfielder", "New midfielder 2": "Midfielder",
    "New forward 1": "Forward", "New forward 2": "Forward",
    "New player 1": None, "New player 2": None,
}
POSITION_ORDER = {"D": 0, "M": 1, "F": 2}   # display order inside a team: defenders, midfielders, forwards, the rest
POSITION_NAMES = {"D": "Defender", "M": "Midfielder", "F": "Forward", "-": "No position"}


def add_new_players(ratings):
    """Adds the 'New ...' slots, each with the average Strength (and Win %) of the regular players."""
    reg = ratings["Matches"] >= REFERENCE_GAMES
    if reg.sum() < 5:
        reg = ratings["Matches"] > 0
    avg = round(float(ratings.loc[reg, "Strength"].mean()), 1)
    win = int(round(ratings.loc[reg, "Win %"].mean()))
    rows = []
    for name, role in NEW_PLAYERS.items():
        letter = role[0] if role else "-"
        rows.append({"Player Name": name, "Strength": avg, "Impact": 0.0, "MVP": 0, "Attack": 50.0, "Matches": 0,
                     "Win %": win, "Forward": 50.0, "Midfielder": 50.0, "Defender": 50.0,
                     "Listed": letter, "Position": letter})
    new = pd.DataFrame(rows).set_index("Player Name")[list(ratings.columns)]
    return pd.concat([ratings, new])


def resolve_positions(pool, roles_map, n_teams):
    """Final position of every selected player.

    Everyone starts in the position he is best at. A player who can play several positions is only moved to
    another of his listed positions when a position lacks players (fewer than one per team), and only if that
    can fully fix the shortage without leaving another position short. Players who lose the least rating
    by moving are moved first."""
    letter_to_role = {r[0]: r for r in ROLES}
    pos = pool["Position"].to_dict()
    options = {p: list(roles_map.get(p, ())) for p in pool.index}
    flexible = [p for p in pool.index if len(options[p]) > 1]

    def counts(assign):
        return {r[0]: sum(1 for v in assign.values() if v == r[0]) for r in ROLES}

    changed = True
    while changed:
        changed = False
        c = counts(pos)
        for role in sorted(ROLES, key=lambda r: c[r[0]]):
            letter = role[0]
            if counts(pos)[letter] >= n_teams:
                continue
            trial = dict(pos)
            while counts(trial)[letter] < n_teams:
                c = counts(trial)
                donors = [p for p in flexible if role in options[p] and trial[p] != letter and c[trial[p]] > n_teams]
                if not donors:
                    break
                p = min(donors, key=lambda p: pool.loc[p, letter_to_role[trial[p]]] - pool.loc[p, role])
                trial[p] = letter
            if counts(trial)[letter] >= n_teams:
                pos = trial
                changed = True
    return pos


def pitch_figure(left_title, left_team, right_title, right_team):
    """Full pitch, left team attacking to the right, right team attacking to the left. Players are placed by
    position: defenders nearest their own goal, then midfielders, then forwards. Only names are drawn.
    Each team is a DataFrame with 'Player Name' and 'Position' (D / M / F / -)."""
    import textwrap
    from matplotlib.patches import Rectangle, Ellipse, Arc

    fig, ax = plt.subplots(figsize=(6.4, 4.2))
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.axis("off")
    ax.add_patch(Rectangle((0, 0), 1, 1, color="#3f8f4f", zorder=0))
    for k in range(10):   # mown stripes
        if k % 2:
            ax.add_patch(Rectangle((k * 0.1, 0), 0.1, 1, color="#3a8549", zorder=0))
    line = dict(color="white", lw=1.6, fill=False, zorder=1)
    ax.add_patch(Rectangle((0.02, 0.04), 0.96, 0.84, **line))                  # touchlines and goal lines
    ax.plot([0.5, 0.5], [0.04, 0.88], color="white", lw=1.6, zorder=1)          # halfway line
    ax.add_patch(Ellipse((0.5, 0.46), 0.14, 0.14 * 6.4 / 4.2, **line))           # centre circle
    for side in (0, 1):
        sign = 1 if side == 0 else -1
        goal_x = 0.02 if side == 0 else 0.98
        ax.add_patch(Rectangle((goal_x if side == 0 else goal_x - 0.14, 0.23), 0.14, 0.46, **line))   # penalty area
        ax.add_patch(Rectangle((goal_x if side == 0 else goal_x - 0.05, 0.35), 0.05, 0.22, **line))   # goal area
        ax.plot([goal_x, goal_x], [0.40, 0.52], color="white", lw=5, zorder=1, solid_capstyle="butt")   # goal
        ax.add_patch(Arc((goal_x + sign * 0.10, 0.46), 0.10, 0.16, theta1=-60 if side == 0 else 120,
                         theta2=60 if side == 0 else 240, color="white", lw=1.6, zorder=1))          # penalty arc
    ax.text(0.03, 0.95, f"{left_title}  \u2192", ha="left", va="center", fontsize=13, fontweight="bold")
    ax.text(0.97, 0.95, f"\u2190  {right_title}", ha="right", va="center", fontsize=13, fontweight="bold")

    depth = {"D": 0.15, "M": 0.30, "F": 0.43}   # distance from own goal line, as a share of the pitch length
    colours = {"D": "#1f5fbf", "M": "#e0a800", "F": "#d1342f", "-": "#6b6b6b"}
    for team, facing_right in ((left_team, True), (right_team, False)):
        for letter, d in depth.items():
            group = team[team["Position"] == letter]
            if letter == "M":   # players with no position sit in midfield (grey)
                group = pd.concat([group, team[~team["Position"].isin(depth)]])
            n = len(group)
            for i, (name, pos) in enumerate(zip(group["Player Name"], group["Position"])):
                y = 0.04 + 0.84 * (i + 1) / (n + 1)
                x = d + (0.035 if n >= 5 and i % 2 else 0)   # stagger crowded lines
                x = x if facing_right else 1 - x
                ax.add_patch(Ellipse((x, y), 0.04, 0.04 * 6.4 / 4.2, color=colours[pos if pos in depth else "-"],
                                     ec="white", lw=1.5, zorder=3))
                label = "\n".join(textwrap.wrap(name, 10, break_long_words=False)) or name
                ax.text(x, y - 0.05, label, ha="center", va="top", fontsize=8, color="white", fontweight="bold",
                        zorder=4, bbox=dict(boxstyle="round,pad=0.15", fc=(0, 0, 0, 0.45), ec="none"))
    fig.tight_layout(pad=0.3)
    return fig


def balance_by_position(strength, groups, n_teams, seed, restarts=200):
    """Split players into `n_teams` teams, position by position.

    1. Players are grouped by position. Each group is dealt out so every team gets the same number of that
       position (when a group does not divide exactly, the spare players go to the teams that currently have the
       fewest players, so team sizes never differ by more than one).
    2. Within those quotas, players of the same position are swapped between teams until the teams' Strength
       is as even as possible (a team with an extra player is expected to be a bit stronger in total).
    Random starts are repeated; one of the best splits found is picked at random, so a new seed gives a new split."""
    strength = np.asarray(strength, float)
    groups = np.asarray(groups)
    n = len(strength)
    excess = strength - strength.mean()   # strength above or below the average player
    same_group = groups[:, None] == groups[None, :]
    rng = np.random.default_rng(seed)
    found = {}

    for _ in range(restarts):
        labels = np.full(n, -1)
        sizes = np.zeros(n_teams)
        for g in rng.permutation(np.unique(groups)):
            members = rng.permutation(np.flatnonzero(groups == g))
            quota = np.full(n_teams, len(members) // n_teams)
            spare = len(members) % n_teams
            for t in sorted(range(n_teams), key=lambda t: (sizes[t], rng.random()))[:spare]:
                quota[t] += 1
            labels[members] = np.repeat(np.arange(n_teams), quota)
            sizes += quota
        while True:
            dev = np.bincount(labels, weights=excess, minlength=n_teams)
            li, lj = labels[:, None], labels[None, :]
            ei = excess[:, None]
            ej = excess[None, :]
            # swap i (team li) with j (team lj): team li gains ej-ei, team lj gains ei-ej
            delta = (dev[li] + ej - ei) ** 2 + (dev[lj] + ei - ej) ** 2 - dev[li] ** 2 - dev[lj] ** 2
            delta = np.where(same_group & (li != lj), delta, 0.0)
            k = np.argmin(delta)
            i, j = divmod(k, n)
            if delta[i, j] >= -1e-9:
                break
            labels[i], labels[j] = labels[j], labels[i]
        key = tuple(sorted(tuple(np.flatnonzero(labels == t)) for t in range(n_teams)))
        dev = np.bincount(labels, weights=excess, minlength=n_teams)
        found[key] = float((dev ** 2).sum())

    best = min(found.values())
    good = [k for k, c in found.items() if c <= best + BALANCE_TOLERANCE]
    if len(good) < 4:  # small pools: still offer a few of the best splits so "generate again" can vary
        good = sorted(found, key=found.get)[:4]
    chosen = list(good[rng.integers(len(good))])
    rng.shuffle(chosen)
    return [list(t) for t in chosen], len(good)


def show_teams(ratings, teams, final_pos, note=""):
    """Shared display: one table per team, the pitch, the balance check and the Strength explanation.
    `teams` is a list of lists of player names; `final_pos` maps each player to D / M / F / -."""
    names = "ABCD"
    n_teams = len(teams)
    cols = st.columns(n_teams)
    summary = []
    team_frames = []
    for t, members in enumerate(teams):
        team = ratings.loc[members].copy()
        team["Position"] = [final_pos[p] for p in team.index]
        team["_order"] = team["Position"].map(POSITION_ORDER).fillna(3)
        team = team.sort_values(["_order", "Strength"], ascending=[True, False]).reset_index()   # D, M, F, then the rest
        team_frames.append(team)
        with cols[t]:
            st.markdown(f"**Team {names[t]}**")
            shown = team[["Player Name", "Position", "Listed", "Matches"]].copy()
            shown["Position"] = shown["Position"].map(POSITION_NAMES)
            st.dataframe(shown.rename(columns={"Listed": "Can play"}), hide_index=True, use_container_width=True)
        summary.append({
            "Team": f"Team {names[t]}",
            "Players": len(team),
            "Total Strength": round(team["Strength"].sum(), 1),
            "Avg Strength": round(team["Strength"].mean(), 1),
            "Defenders": int((team["Position"] == "D").sum()),
            "Midfielders": int((team["Position"] == "M").sum()),
            "Forwards": int((team["Position"] == "F").sum()),
            "No position": int((team["Position"] == "-").sum()),
            "Avg Win %": round(team["Win %"].mean()),
        })
    st.markdown("**Pitch view**")
    for first in range(0, len(team_frames) - 1, 2):   # 2 teams = one pitch; 4 teams = two pitches (A v B, C v D)
        fig = pitch_figure(f"Team {names[first]}", team_frames[first], f"Team {names[first + 1]}", team_frames[first + 1])
        st.pyplot(fig, use_container_width=True)
        plt.close(fig)
    st.caption("Left team attacks to the right, right team to the left. Defenders (blue) are nearest their own goal, "
               "then midfielders (yellow), then forwards (red). Players with no position are shown in grey in midfield.")
    summary_df = pd.DataFrame(summary)
    st.markdown("**Balance check**")
    st.dataframe(summary_df, hide_index=True, use_container_width=True)
    gap = summary_df["Avg Strength"].max() - summary_df["Avg Strength"].min()
    st.caption(f"Gap in average Strength between the strongest and weakest team: {gap:.1f} points. " + note)

    with st.expander("How is Strength calculated?"):
        st.markdown(
            "**Strength** is based on each player's **Impact**: how much better (or worse) their team does "
            "when they play, measured in goals per match. Every match in the spreadsheet is used. A team's goal "
            "difference is explained by who played on each side, and all matches are solved together, so a player is "
            "credited for results *after accounting for their teammates and their opponents* (not just their own goals). "
            "Blowouts count as at most 5 goals. **Players with few games are penalised**: a player keeps only "
            f"games / (games + {IMPACT_EXTRA_SHRINK}) of their rating (for example about {2 / (2 + IMPACT_EXTRA_SHRINK):.0%} with 2 games, "
            f"{8 / (8 + IMPACT_EXTRA_SHRINK):.0%} with 8, {30 / (30 + IMPACT_EXTRA_SHRINK):.0%} with 30), "
            "so a great run over a handful of matches does not make anyone a star.\n\n"
            "**MVP awards** are then added as a bonus: the first award counts about 80% of a full "
            f"award, each further award counts fully, up to {MVP_CAP}. Each full award is worth "
            f"{MVP_GOALS_PER_AWARD} goals per match of Impact (setting `MVP_GOALS_PER_AWARD`), reduced by the same few-games penalty. "
            f"**Goals scored per game** add a bonus too: {GOALS_WEIGHT} goals per match of Impact for each standard deviation "
            "above the average regular **of the same position** (a defender is compared with defenders, a forward with forwards; below average counts against), with the same few-games penalty. "
            f"**Assists per game** work the same way, at {ASSISTS_WEIGHT} per standard deviation.\n\n"
            "Strength rescales Impact so an average regular is about 50 and the spread is about 10."
            + (" **Manual adjustments** (set by hand): "
               + ", ".join(f"{k} {v:+.0f}" for k, v in MANUAL_ADJUSTMENT.items()) + "." if MANUAL_ADJUSTMENT else "")
        )


def render_auto(ratings, roles_map):
    st.caption("Builds balanced teams from the All Time stats. Pick the players who turned up and choose 2 or 4 teams. "
               "Players are split by position first, so every team gets the same number of defenders, midfielders and "
               "forwards, then balanced on Strength. Press the button again for a different, similarly balanced split.")

    n_teams = st.radio("Number of teams", TEAM_COUNTS, horizontal=True, key="tg_teams")
    # Quick buttons: the 15 players with the most games. Click to add or remove from the "All players" list below.
    top15 = list(ratings[~ratings.index.isin(list(NEW_PLAYERS))].sort_values(["Matches", "Strength"], ascending=False).head(15).index)

    def toggle_player(player):
        current = list(st.session_state.get("tg_players", []))
        if player in current:
            current.remove(player)
        else:
            current.append(player)
        st.session_state["tg_players"] = current

    st.markdown("**Players available**")
    st.caption("Quick pick: the 15 players with the most games. Click to add or remove.")
    # Small, tightly packed buttons (the CSS needs a Streamlit version that supports container keys; without it
    # the buttons just keep the default look).
    st.markdown(
        "<style>"
        ".st-key-tg_quick_box,.st-key-tg_quick_box>[data-testid='stVerticalBlock']"
        "{flex-direction:row!important;flex-wrap:wrap!important;gap:0.25rem!important;align-items:center;}"
        ".st-key-tg_quick_box [data-testid='stElementContainer'],.st-key-tg_quick_box [data-testid='element-container']"
        "{width:auto!important;flex:0 0 auto!important;min-width:0!important;}"
        ".st-key-tg_quick_box button{padding:0.1rem 0.55rem;min-height:1.7rem;font-size:0.8rem;line-height:1.2;}"
        "</style>", unsafe_allow_html=True)
    try:
        box = st.container(key="tg_quick_box")
    except TypeError:
        box = st.container()
    selected_now = st.session_state.get("tg_players", [])
    with box:
        for player in top15:   # no columns: Streamlit stacks columns one per row on phones, plain buttons just wrap
            st.button(player, key=f"tg_quick_{player}",
                      type="primary" if player in selected_now else "secondary",
                      on_click=toggle_player, args=(player,))

    chosen = st.multiselect("All players", sorted(p for p in ratings.index if p not in NEW_PLAYERS) + list(NEW_PLAYERS),
                            key="tg_players",
                            help="The 'New ...' slots are for people with no stats yet. They get the average Strength of the regulars.")
    minimum = MIN_PER_TEAM * n_teams
    ready = len(chosen) >= minimum
    if ready:
        low, extra = divmod(len(chosen), n_teams)
        st.caption(f"{len(chosen)} players selected: " + (f"{n_teams} teams of {low}." if extra == 0 else
                   f"{extra} team{'s' if extra > 1 else ''} of {low + 1} and {n_teams - extra} of {low}."))
    else:
        st.info(f"Select at least {minimum} players ({MIN_PER_TEAM} per team). {len(chosen)} selected so far.")

    signature = (n_teams, tuple(sorted(chosen)))
    if st.button("Generate teams", disabled=not ready, key="tg_go"):
        seed = st.session_state.get("tg_seed", 0) + 1
        st.session_state["tg_seed"] = seed
        pool = ratings.loc[sorted(chosen)]
        final_pos = resolve_positions(pool, roles_map, n_teams)
        teams, n_options = balance_by_position(pool["Strength"], [final_pos[p] for p in pool.index], n_teams, seed)
        st.session_state["tg_result"] = {
            "signature": signature,
            "positions": final_pos,
            "teams": [[pool.index[i] for i in t] for t in teams],
            "options": n_options,
        }

    result = st.session_state.get("tg_result")
    if not ready or not result or result["signature"] != signature:
        return

    show_teams(ratings, result["teams"], result.get("positions") or ratings["Position"].to_dict(),
               f"{result['options']} candidate split(s) were considered this round.")
    with st.expander("How are the teams built?"):
        st.markdown(
            "1. **Every player is placed in one position.** A player listed in one position is placed there. "
            "Players with no position in the sheet form a separate group. Teams are shown defenders first, then "
            "midfielders, then forwards.\n"
            "2. **Each position group is dealt out evenly.** With 2 teams, a group of 4 defenders gives 2 to each team. "
            "If a group doesn't divide exactly, the spare players go to the teams with the fewest "
            "players so far, so team sizes never differ by more than one.\n"
            "3. **A player who can play several positions** starts in the one he is best at. He is only moved to another "
            "of his listed positions when that position has fewer players than teams (so a team would have none), "
            "and the player who loses the least by moving goes first.\n"
            "4. **New players:** the 'New ...' slots are for people with no stats. They get the average Strength of the "
            "regulars and the position in their name ('New player' has no position).\n"
            "5. **Strength is balanced within those groups.** Players of the same position are swapped between teams "
            "until the teams' Strength is as even as possible, and one of the best splits is picked at random."
        )


def render_manual(ratings):
    st.caption("Build the teams yourself: pick the players for each team. A player can only be in one team. "
               "Everything else (tables, pitch, balance check) is shown as in the Automatic tab.")
    n_teams = st.radio("Number of teams", TEAM_COUNTS, horizontal=True, key="mt_teams")
    everyone = sorted(p for p in ratings.index if p not in NEW_PLAYERS) + list(NEW_PLAYERS)
    keys = [f"mt_team_{t}" for t in range(n_teams)]
    picked = {k: list(st.session_state.get(k, [])) for k in keys}
    cols = st.columns(n_teams)
    for t, k in enumerate(keys):
        taken = {p for other, ps in picked.items() if other != k for p in ps}
        with cols[t]:
            st.multiselect(f"Team {'ABCD'[t]}", [p for p in everyone if p not in taken], key=k)
    teams = [list(st.session_state.get(k, [])) for k in keys]
    if any(len(t) == 0 for t in teams):
        st.info("Add at least one player to every team to see the teams.")
        return
    show_teams(ratings, teams, ratings["Position"].to_dict())


@fragment
def render_team_generator(stats):
    st.subheader("Team Generator")
    ratings = assign_positions(build_ratings(stats, player_impact(lineups_df), positions_map),
                               stats, player_off_def(lineups_df), positions_map)
    if unknown_positions:
        st.warning("Position labels not recognised (ignored): " + ", ".join(unknown_positions)
                   + ". Use Defender, Midfielder or Forward.")

    ratings = add_new_players(ratings)
    roles_map = {**positions_map, **{k: ((v,) if v else ()) for k, v in NEW_PLAYERS.items()}}
    tab_auto, tab_manual = st.tabs(["Automatic", "Manual mode"])
    with tab_auto:
        render_auto(ratings, roles_map)
    with tab_manual:
        render_manual(ratings)


# ---------------------------------------------------------------------------
# Player stats tab
# ---------------------------------------------------------------------------
MIN_TOGETHER = 3        # teammate / opponent charts: at least this many games together
MIN_ABSENT_GAMES = 5    # "without him" win %: at least this many teammate-games
MIN_RATED_KDE = 4       # smooth rating curve only with at least this many ratings (raise to 5+ as more ratings are recorded)
RATING_BW = 0.5         # fixed smoothing width (rating points) so curves are comparable between players
FORM_WINDOW = 5         # rolling average window for the form chart
PS_ACCENT = "#2a6fdb"
PS_GREY = "#9aa0a6"
RESULT_COLOURS = {"W": "#2e9e5b", "D": "#e0a800", "L": "#d1342f"}
ROLE_PLURAL = {"Defender": "defenders", "Midfielder": "midfielders", "Forward": "forwards"}

# Spotlight cards per position: (column in the metrics table, label, format, higher is better)
SPOTLIGHT = {
    "Defender": [("Goals conceded/G", "Goals conceded / game", "{:.2f}", False),
                 ("Clean sheet %", "Clean sheets", "{:.0f}%", True),
                 ("Defender score", "Defender score", "{:.1f}", True),
                 ("Impact", "Impact (goals/match)", "{:+.2f}", True)],
    "Midfielder": [("Assists/G", "Assists / game", "{:.2f}", True),
                   ("G+A/G", "Goals + assists / game", "{:.2f}", True),
                   ("Midfielder score", "Midfielder score", "{:.1f}", True),
                   ("Avg rating", "Average rating", "{:.2f}", True)],
    "Forward": [("Goals/G", "Goals / game", "{:.2f}", True),
                ("Goal share %", "Share of team goals", "{:.0f}%", True),
                ("Scored in %", "Scored in matches", "{:.0f}%", True),
                ("Forward score", "Forward score", "{:.1f}", True)],
    None: [("Goals/G", "Goals / game", "{:.2f}", True),
           ("Assists/G", "Assists / game", "{:.2f}", True),
           ("G+A/G", "Goals + assists / game", "{:.2f}", True),
           ("Impact", "Impact (goals/match)", "{:+.2f}", True)],
}

# Radar axes per position: (column, label, higher is better). Each axis is a percentile against comparable players.
RADAR_AXES = {
    "Defender": [("Defender score", "Defender score", True), ("Impact", "Impact", True),
                 ("Goals conceded/G", "Few goals conceded", False), ("Clean sheet %", "Clean sheets", True),
                 ("Win %", "Win %", True), ("Avg rating", "Avg rating", True)],
    "Midfielder": [("Assists/G", "Assists / game", True), ("G+A/G", "Goals + assists / game", True),
                   ("Impact", "Impact", True), ("Win %", "Win %", True),
                   ("Avg rating", "Avg rating", True), ("MVP/G", "MVPs / game", True)],
    "Forward": [("Goals/G", "Goals / game", True), ("Goal share %", "Share of team goals", True),
                ("Scored in %", "Scored in matches", True), ("Forward score", "Forward score", True),
                ("Win %", "Win %", True), ("Avg rating", "Avg rating", True)],
    None: [("Goals/G", "Goals / game", True), ("Assists/G", "Assists / game", True),
           ("Win %", "Win %", True), ("Avg rating", "Avg rating", True),
           ("MVP/G", "MVPs / game", True), ("Impact", "Impact", True)],
}


def longest_run(flags):
    best = cur = 0
    for f in flags:
        cur = cur + 1 if f else 0
        best = max(best, cur)
    return best


def player_log(df, player):
    """One row per match the player played, oldest first."""
    d = prepare_matches(df)
    d = d[d["Player Name"] == player].sort_values(["Date", "Match ID"]).copy()
    mvp = matches_df.drop_duplicates("Match ID").set_index("Match ID")["MVP"]
    d["MVP Award"] = d["Match ID"].map(mvp).eq(player)
    d["Result Letter"] = np.select([d["Win"] == 1, d["Loss"] == 1], ["W", "L"], default="D")
    d["Game #"] = np.arange(1, len(d) + 1)
    return d.reset_index(drop=True)


def metrics_table(period_df, ratings):
    """One row per player in the period with every per-game / percentage metric used by the Player stats tab.
    Strength-type columns (Impact and the position scores) come from the All Time ratings."""
    d = prepare_matches(period_df)
    # MVP awards counted exactly like the leaderboards: by name, from the Matches sheet, for matches in the period
    period_mvps = matches_df.loc[matches_df["Match ID"].isin(period_df["Match ID"]), "MVP"]
    d["Clean"] = (d["Opp Score"] == 0).astype(int)
    d["Scored"] = (d["Goals Scored"] > 0).astype(int)
    g = d.groupby("Player Name")
    n = g.size()
    t = pd.DataFrame({
        "Matches": n,
        "Won": g["Win"].sum(), "Drew": g["Draw"].sum(), "Lost": g["Loss"].sum(),
        "Goals": g["Goals Scored"].sum(), "Assists": g["Assists"].sum(),
        "Own Goals": g["Own Goals"].sum(),
        "Avg rating": g["Evaluation"].mean(), "Rated": g["Evaluation"].count(),
        "Goals conceded/G": g["Opp Score"].mean(),
        "Clean sheet %": g["Clean"].mean() * 100,
        "Scored in %": g["Scored"].mean() * 100,
        "Win %": g["Win"].mean() * 100,
    })
    t["MVPs"] = t.index.map(period_mvps.value_counts()).fillna(0).astype(int)
    t["Goals/G"] = t["Goals"] / n
    t["Assists/G"] = t["Assists"] / n
    t["G+A/G"] = (t["Goals"] + t["Assists"]) / n
    t["MVP/G"] = t["MVPs"] / n
    team_goals = g["Team Score"].sum()
    t["Goal share %"] = (t["Goals"] / team_goals.replace(0, np.nan) * 100).fillna(0)
    r = ratings.reindex(t.index)
    t["Impact"] = r["Impact"]
    t["Strength"] = r["Strength"]
    t["Defender score"] = r["Defender"]
    t["Midfielder score"] = r["Midfielder"]
    t["Forward score"] = r["Forward"]
    return t


def reference_pool(metrics, role):
    """Players a selected player is compared with: regulars of the same position (at least 3), else all regulars."""
    reg = metrics.index[metrics["Matches"] >= REFERENCE_GAMES]
    if len(reg) < 5:
        reg = metrics.index[metrics["Matches"] > 0]
    if role:
        same = [p for p in reg if role in positions_map.get(p, ())]
        if len(same) >= 3:
            return pd.Index(same), ROLE_PLURAL[role]
    return pd.Index(reg), "regulars"


def rank_text(metrics, pool, player, col, higher=True):
    vals = metrics.loc[pool, col].dropna()
    if player not in vals.index:
        return "not enough games to rank"
    v = vals[player]
    rank = int((vals > v).sum() + 1) if higher else int((vals < v).sum() + 1)
    return f"#{rank} of {len(vals)}"


def percentile(pool_values, v):
    s = pool_values.dropna()
    if s.empty:
        return np.nan
    return 100 * ((s < v).sum() + 0.5 * (s == v).sum()) / len(s)


def radar_figure(metrics, pool, player, axes, group_label):
    labels, vals, raw = [], [], []
    for col, label, higher in axes:
        v = metrics.loc[player, col]
        if pd.isna(v):
            continue
        sign = 1 if higher else -1
        p = percentile(metrics.loc[pool, col] * sign, v * sign)
        if pd.isna(p):
            continue
        labels.append(label)
        vals.append(round(float(p), 0))
        raw.append(float(v))
    if len(labels) < 3:
        return None
    theta = labels + [labels[0]]
    fig = go.Figure()
    fig.add_trace(go.Scatterpolar(r=[50] * len(theta), theta=theta, name=f"Median of {group_label}",
                                  mode="lines", line=dict(color=PS_GREY, dash="dot")))
    fig.add_trace(go.Scatterpolar(r=vals + [vals[0]], theta=theta, name=player, fill="toself",
                                  mode="lines+markers", line=dict(color=PS_ACCENT),
                                  customdata=raw + [raw[0]],
                                  hovertemplate="%{theta}<br>percentile %{r:.0f}<br>value %{customdata:.2f}<extra></extra>"))
    fig.update_layout(polar=dict(radialaxis=dict(range=[0, 100], tickvals=[25, 50, 75, 100])),
                      height=380, margin=dict(l=50, r=50, t=20, b=20),
                      legend=dict(orientation="h", y=-0.1))
    return fig


def form_figure(log):
    rated = log.dropna(subset=["Evaluation"])
    has_rating = not rated.empty
    rows = 2 if has_rating else 1
    fig = make_subplots(rows=rows, cols=1, shared_xaxes=True, vertical_spacing=0.08,
                        row_heights=[0.6, 0.4] if has_rating else [1.0])
    if has_rating:
        fig.add_trace(go.Scatter(x=rated["Date"], y=rated["Evaluation"], mode="lines+markers", name="Rating",
                                 line=dict(color=PS_ACCENT)), row=1, col=1)
        roll = rated["Evaluation"].rolling(FORM_WINDOW, min_periods=3).mean()
        fig.add_trace(go.Scatter(x=rated["Date"], y=roll, mode="lines", name=f"{FORM_WINDOW}-match average",
                                 line=dict(color="#e07b00", dash="dash")), row=1, col=1)
        fig.update_yaxes(title_text="Rating", row=1, col=1)
    fig.add_trace(go.Bar(x=log["Date"], y=log["Goals Scored"], name="Goals", marker_color="#d1342f"), row=rows, col=1)
    fig.add_trace(go.Bar(x=log["Date"], y=log["Assists"], name="Assists", marker_color="#1f5fbf"), row=rows, col=1)
    fig.update_yaxes(title_text="Goals / assists", row=rows, col=1)
    fig.update_layout(barmode="group", hovermode="x unified", height=460 if has_rating else 280,
                      margin=dict(l=10, r=10, t=20, b=10), legend=dict(orientation="h", y=1.08))
    return fig


def cumulative_figure(period_df, log, metric, pool, player):
    col = "Goals Scored" if metric == "Goals" else "Assists"
    d = prepare_matches(period_df)
    d = d[d["Player Name"].isin(pool)].sort_values(["Player Name", "Date", "Match ID"])
    d["k"] = d.groupby("Player Name").cumcount() + 1
    d["cum"] = d.groupby("Player Name")[col].cumsum()
    avg = d.groupby("k")["cum"].mean()
    count = d.groupby("k").size()
    avg = avg[count >= max(3, int(np.ceil(0.5 * len(pool))))]   # only while at least half the group is still counted
    fig = go.Figure()
    if not avg.empty:
        fig.add_trace(go.Scatter(x=avg.index, y=avg.values, mode="lines", name="Group average",
                                 line=dict(color=PS_GREY, dash="dot")))
    fig.add_trace(go.Scatter(x=log["Game #"], y=log[col].cumsum(), mode="lines+markers", name=player,
                             line=dict(color=PS_ACCENT, shape="hv")))
    fig.update_layout(xaxis_title="Games played", yaxis_title=f"Cumulative {metric.lower()}",
                      hovermode="x unified", height=340, margin=dict(l=10, r=10, t=20, b=10),
                      legend=dict(orientation="h", y=1.1))
    return fig


def kde_curve(values, grid, bw=RATING_BW):
    """Gaussian kernel density estimate with a fixed bandwidth (area under the curve = 1)."""
    v = np.asarray(values, float)
    z = (grid[:, None] - v[None, :]) / bw
    return (np.exp(-0.5 * z ** 2) / np.sqrt(2 * np.pi) / bw).mean(axis=1)


def rating_distribution_figure(log, others, player, compare_label):
    own = log[["Date", "Evaluation"]].dropna()
    all_ratings = pd.to_numeric(lineups_df["Evaluation"], errors="coerce").dropna()
    lo = max(1.0, float(np.floor(all_ratings.min() - 0.5)))
    hi = min(10.0, float(np.ceil(all_ratings.max() + 0.5)))
    grid = np.linspace(lo, hi, 240)
    fig = go.Figure()
    if len(others) >= MIN_RATED_KDE:
        fig.add_trace(go.Scatter(x=grid, y=kde_curve(others.values, grid), mode="lines", name=compare_label,
                                 fill="tozeroy", line=dict(color=PS_GREY), opacity=0.5))
    smooth = len(own) >= MIN_RATED_KDE
    if smooth:
        fig.add_trace(go.Scatter(x=grid, y=kde_curve(own["Evaluation"].values, grid), mode="lines", name=player,
                                 fill="tozeroy", line=dict(color=PS_ACCENT), opacity=0.6))
        fig.add_vline(x=float(own["Evaluation"].mean()), line_dash="dash", line_color=PS_ACCENT,
                      annotation_text=f"mean {own['Evaluation'].mean():.2f}", annotation_position="top")
        fig.add_vline(x=float(own["Evaluation"].median()), line_dash="dot", line_color="#e07b00",
                      annotation_text=f"median {own['Evaluation'].median():.2f}", annotation_position="bottom right")
    # one tick per rated match, so the curve never looks more precise than the data
    fig.add_trace(go.Scatter(x=own["Evaluation"], y=[0] * len(own), mode="markers", name="Rated matches",
                             marker=dict(symbol="line-ns-open", size=16, line=dict(width=2, color=PS_ACCENT)),
                             text=own["Date"].dt.strftime("%d %b %Y"),
                             hovertemplate="%{x} on %{text}<extra></extra>"))
    fig.update_layout(xaxis_title="Rating", yaxis=dict(showticklabels=False, title="Density"),
                      height=340, margin=dict(l=10, r=10, t=30, b=10), legend=dict(orientation="h", y=1.12))
    fig.update_xaxes(range=[lo, hi])
    return fig, smooth


def pair_table(period_df, player, same_team=True):
    """Result of `player` against / alongside every other player: games, W/D/L and win %."""
    d = prepare_matches(period_df)[["Match ID", "Team (A/B)", "Player Name", "Win", "Draw", "Loss"]]
    mine = d[d["Player Name"] == player][["Match ID", "Team (A/B)", "Win", "Draw", "Loss"]]
    mine = mine.rename(columns={"Team (A/B)": "mine", "Win": "pW", "Draw": "pD", "Loss": "pL"})
    j = d[d["Player Name"] != player].merge(mine, on="Match ID")
    j = j[(j["Team (A/B)"] == j["mine"]) if same_team else (j["Team (A/B)"] != j["mine"])]
    if j.empty:
        return pd.DataFrame(columns=["Games", "W", "D", "L", "Win %"])
    g = j.groupby("Player Name")
    t = pd.DataFrame({"Games": g.size(), "W": g["pW"].sum(), "D": g["pD"].sum(), "L": g["pL"].sum()})
    t["Win %"] = t["W"] / t["Games"] * 100
    return t


def pair_figure(table, own_win, title):
    t = table.sort_values(["Win %", "Games"], ascending=False)
    if len(t) > 16:
        t = pd.concat([t.head(8), t.tail(8)])
    colours = [RESULT_COLOURS["W"] if v >= own_win else RESULT_COLOURS["L"] for v in t["Win %"]]
    fig = go.Figure(go.Bar(
        x=t["Win %"], y=t.index, orientation="h", marker_color=colours,
        text=[f"{int(w)}-{int(d)}-{int(l)}" for w, d, l in zip(t["W"], t["D"], t["L"])], textposition="outside",
        hovertemplate="%{y}: %{x:.0f}% wins<extra></extra>"))
    fig.add_vline(x=own_win, line_dash="dash", line_color=PS_GREY,
                  annotation_text=f"player average {own_win:.0f}%", annotation_position="top")
    fig.update_layout(title=title, xaxis=dict(range=[0, 115], title="Win %"),
                      yaxis=dict(autorange="reversed"), height=max(220, 70 + 26 * len(t)),
                      margin=dict(l=10, r=10, t=50, b=10))
    return fig


def absence_effect(period_df, player, together):
    """Win % of the player's usual teammates in matches he did not play (None when there is too little data)."""
    d = prepare_matches(period_df)
    played = set(d.loc[d["Player Name"] == player, "Match ID"])
    usual = together.index[together["Games"] >= MIN_TOGETHER]
    away = d[d["Player Name"].isin(usual) & ~d["Match ID"].isin(played)]
    if len(away) < MIN_ABSENT_GAMES:
        return None, len(away)
    return float(away["Win"].mean() * 100), len(away)


def attendance_figure(period_df, played_ids):
    m = period_df.drop_duplicates("Match ID")[["Match ID", "Date"]].sort_values("Date")
    was_there = m["Match ID"].isin(played_ids)
    fig = go.Figure(go.Bar(
        x=m["Date"], y=[1] * len(m), marker_color=[PS_ACCENT if p else "#d0d3d8" for p in was_there],
        text=["Played" if p else "Missed" for p in was_there], hovertemplate="%{x|%d %b %Y}: %{text}<extra></extra>"))
    fig.update_layout(height=110, margin=dict(l=10, r=10, t=10, b=10), showlegend=False,
                      yaxis=dict(visible=False), bargap=0.15)
    return fig


def result_tiles(letters):
    tiles = "".join(
        f"<span style='display:inline-block;width:2rem;height:2rem;line-height:2rem;text-align:center;"
        f"margin-right:0.25rem;border-radius:0.4rem;color:white;font-weight:700;background:{RESULT_COLOURS[r]}'>{r}</span>"
        for r in letters)
    return tiles


def show_card(col, label, value, sub=None):
    with col:
        st.metric(label, value)
        if sub:
            st.caption(sub)


@fragment
def render_player_stats():
    st.subheader("Player Stats")
    st.caption("Pick a player to see their record, form and profile. Strength, Impact and the position scores are "
               "the All Time ones from the Team Generator; everything else follows the period you choose.")

    period = st.radio("Period", ["All Time", "2027 Season", "2026 Season"], horizontal=True, key="ps_period")
    period_df = {"All Time": lineups_df, "2027 Season": in_season(SEASON_2027),
                 "2026 Season": in_season(SEASON_2026)}[period]
    if period_df.empty:
        st.info("No matches played in this period yet.")
        return

    players = sorted(period_df["Player Name"].dropna().unique())
    most_games = period_df["Player Name"].value_counts().idxmax()
    player = st.selectbox("Player", players, index=players.index(most_games), key="ps_player")

    stats_all = compute_player_stats(lineups_df, matches_df["MVP"])
    ratings = assign_positions(build_ratings(stats_all, player_impact(lineups_df), positions_map),
                               stats_all, player_off_def(lineups_df), positions_map)
    metrics = metrics_table(period_df, ratings)
    log = player_log(period_df, player)
    me = metrics.loc[player]

    # Position used for the spotlight and the radar
    listed = list(positions_map.get(player, ()))
    letter_to_role = {r[0]: r for r in ROLES}
    assigned = letter_to_role.get(ratings.loc[player, "Position"]) if player in ratings.index else None
    if len(listed) > 1:
        role = st.radio("Show stats for position", listed,
                        index=listed.index(assigned) if assigned in listed else 0,
                        horizontal=True, key=f"ps_role_{player}")
    else:
        role = listed[0] if listed else None
    pool, group_label = reference_pool(metrics, role)
    everyone = metrics.index

    # ---- Headline numbers ----
    rated_n = int(me["Rated"])
    n_matches_period = period_df["Match ID"].nunique()
    cols = st.columns(6)
    show_card(cols[0], "Matches played", int(me["Matches"]), rank_text(metrics, everyone, player, "Matches") + " players")
    show_card(cols[1], "Record (W-D-L)", f"{int(me['Won'])}-{int(me['Drew'])}-{int(me['Lost'])}")
    show_card(cols[2], "Win %", f"{me['Win %']:.0f}%",
              rank_text(metrics, pool, player, "Win %") + f" {group_label}")
    show_card(cols[3], "Goals", int(me["Goals"]), rank_text(metrics, everyone, player, "Goals") + " players")
    show_card(cols[4], "Assists", int(me["Assists"]), rank_text(metrics, everyone, player, "Assists") + " players")
    show_card(cols[5], "MVP awards", int(me["MVPs"]), rank_text(metrics, everyone, player, "MVPs") + " players")
    cols = st.columns(6)
    show_card(cols[0], "Average rating", "n/a" if pd.isna(me["Avg rating"]) else f"{me['Avg rating']:.2f}",
              f"{rated_n} rated game{'s' if rated_n != 1 else ''}")
    show_card(cols[1], "Goals + assists / game", f"{me['G+A/G']:.2f}",
              rank_text(metrics, pool, player, "G+A/G") + f" {group_label}")
    show_card(cols[2], "Own goals", int(me["Own Goals"]))
    show_card(cols[3], "Strength (All Time)", "n/a" if pd.isna(me["Strength"]) else f"{me['Strength']:.1f}")
    show_card(cols[4], "Position", role if role else "None listed",
              ("Also: " + ", ".join(p for p in listed if p != role)) if len(listed) > 1 else None)
    show_card(cols[5], "Attendance", f"{me['Matches'] / n_matches_period * 100:.0f}%",
              f"{int(me['Matches'])} of {n_matches_period} matches")
    if len(pool) and player not in pool:
        st.caption(f"{player} has fewer than {REFERENCE_GAMES} games in this period, so comparisons and ranks "
                   "against regulars are only indicative.")

    # ---- Position spotlight ----
    st.markdown(f"#### {role if role else 'Player'} spotlight")
    cards = SPOTLIGHT[role if role in SPOTLIGHT else None]
    cols = st.columns(len(cards))
    for c, (col, label, fmt_, higher) in zip(cols, cards):
        v = me[col]
        show_card(c, label, "n/a" if pd.isna(v) else fmt_.format(v),
                  rank_text(metrics, pool, player, col, higher) + f" {group_label}")
    if role == "Defender":
        st.caption("Goals conceded and clean sheets are team results (the whole side defends), so read them next to "
                   "the Defender score and Impact, which adjust for teammates and opponents.")
    elif role == "Midfielder":
        st.caption("Midfielders are judged on creating as much as scoring, so assists and goals + assists lead.")
    elif role == "Forward":
        st.caption("Share of team goals = the player's goals divided by all goals his teams scored in his matches.")

    # ---- Form ----
    st.markdown("#### Form over time")
    rated = log["Evaluation"].dropna()
    if len(rated) >= FORM_WINDOW + 1:
        st.caption(f"Last {FORM_WINDOW} ratings average {rated.tail(FORM_WINDOW).mean():.2f} "
                   f"(period average {rated.mean():.2f}).")
    elif rated.empty:
        st.caption("No ratings recorded for this player in this period, so only goals and assists are shown.")
    st.plotly_chart(form_figure(log), use_container_width=True, key=f"ps_form_{player}_{period}")

    # ---- Profile (radar) and results ----
    left, right = st.columns(2)
    with left:
        st.markdown("#### Profile")
        radar = radar_figure(metrics, pool, player, RADAR_AXES[role if role in RADAR_AXES else None], group_label)
        if radar is None:
            st.info("Not enough data to draw the profile yet.")
        else:
            st.plotly_chart(radar, use_container_width=True, key=f"ps_radar_{player}_{period}_{role}")
            st.caption(f"Each axis is a percentile against {group_label} (50 = the middle one, 100 = best). "
                       "Axes with no data for this player are left out.")
    with right:
        st.markdown("#### Results")
        pie = go.Figure(go.Pie(labels=["Won", "Drew", "Lost"],
                               values=[int(me["Won"]), int(me["Drew"]), int(me["Lost"])], hole=0.55, sort=False,
                               marker=dict(colors=[RESULT_COLOURS["W"], RESULT_COLOURS["D"], RESULT_COLOURS["L"]]),
                               textinfo="label+value"))
        pie.update_layout(height=260, margin=dict(l=10, r=10, t=10, b=10), showlegend=False,
                          annotations=[dict(text=f"{me['Win %']:.0f}%<br>wins", x=0.5, y=0.5, showarrow=False)])
        st.plotly_chart(pie, use_container_width=True, key=f"ps_pie_{player}_{period}")
        st.markdown("**Last 10 matches** (oldest to newest)")
        st.markdown(result_tiles(log["Result Letter"].tail(10)), unsafe_allow_html=True)

    # ---- Cumulative ----
    st.markdown("#### Cumulative goals and assists")
    metric = st.radio("Stat", ["Goals", "Assists"], horizontal=True, key="ps_cum_metric")
    st.plotly_chart(cumulative_figure(period_df, log, metric, pool, player), use_container_width=True,
                    key=f"ps_cum_{player}_{period}_{metric}_{role}")
    st.caption(f"The dotted line is the average of {group_label}, drawn while at least half of them have played "
               "that many games.")

    # ---- Rating distribution ----
    st.markdown("#### Rating distribution")
    compare = st.radio("Compare with", ["All other players", "Same position"], horizontal=True, key="ps_cmp")
    others_df = period_df[period_df["Player Name"] != player]
    if compare == "Same position" and role:
        others_df = others_df[others_df["Player Name"].map(lambda p: role in positions_map.get(p, ()))]
        compare_label = f"Other {ROLE_PLURAL[role]}"
    else:
        compare_label = "All other players"
    others = pd.to_numeric(others_df["Evaluation"], errors="coerce").dropna()
    if rated.empty:
        st.info("No ratings recorded for this player in this period.")
    else:
        fig, smooth = rating_distribution_figure(log, others, player, compare_label)
        st.plotly_chart(fig, use_container_width=True, key=f"ps_kde_{player}_{period}_{compare}_{role}")
        if smooth:
            st.caption(f"Smoothed with a fixed width of {RATING_BW} rating points so curves can be compared. "
                       "Each tick at the bottom is one rated match.")
        else:
            st.caption(f"Only {len(rated)} rating{'s' if len(rated) != 1 else ''} (a smooth curve needs "
                       f"{MIN_RATED_KDE}+), so just the individual ratings are shown.")

    # ---- Teammates and opponents ----
    st.markdown("#### Teammates and opponents")
    mates = pair_table(period_df, player, same_team=True)
    foes = pair_table(period_df, player, same_team=False)
    left, right = st.columns(2)
    with left:
        shown = mates[mates["Games"] >= MIN_TOGETHER]
        if shown.empty:
            st.info(f"No teammate has played {MIN_TOGETHER}+ games with {player} yet.")
        else:
            st.plotly_chart(pair_figure(shown, me["Win %"], "Win % with each teammate"),
                            use_container_width=True, key=f"ps_mates_{player}_{period}")
    with right:
        shown = foes[foes["Games"] >= MIN_TOGETHER]
        if shown.empty:
            st.info(f"No opponent has been faced {MIN_TOGETHER}+ times yet.")
        else:
            st.plotly_chart(pair_figure(shown, me["Win %"], "Win % against each opponent"),
                            use_container_width=True, key=f"ps_foes_{player}_{period}")
    st.caption(f"Only players met at least {MIN_TOGETHER} times. Labels show wins-draws-losses. Green bars are above "
               "the player's own win %, red below.")
    without, n_away = absence_effect(period_df, player, mates)
    if without is None:
        st.caption("Win % with vs without him: not enough matches where his usual teammates played without him.")
    else:
        st.caption(f"**With vs without:** the team wins {me['Win %']:.0f}% of the time when {player} plays. His usual "
                   f"teammates (those with {MIN_TOGETHER}+ games alongside him) win {without:.0f}% in the "
                   f"{n_away} games they played without him.")

    # ---- Records and streaks ----
    st.markdown("#### Records and streaks")
    best_goal_row = log.loc[log["Goals Scored"].idxmax()]
    cols = st.columns(5)
    show_card(cols[0], "Longest winning run", longest_run(log["Win"] == 1), "games played in a row")
    show_card(cols[1], "Longest unbeaten run", longest_run(log["Loss"] == 0), "games played in a row")
    show_card(cols[2], "Longest scoring run", longest_run(log["Goals Scored"] > 0), "games with a goal in a row")
    show_card(cols[3], "Most goals in a match", int(best_goal_row["Goals Scored"]),
              best_goal_row["Date"].strftime("%d %b %Y") if best_goal_row["Goals Scored"] > 0 else None)
    if rated.empty:
        show_card(cols[4], "Best / worst rating", "n/a")
    else:
        top, low = log.loc[log["Evaluation"].idxmax()], log.loc[log["Evaluation"].idxmin()]
        show_card(cols[4], "Best / worst rating", f"{top['Evaluation']:g} / {low['Evaluation']:g}",
                  f"{top['Date'].strftime('%d %b %y')} / {low['Date'].strftime('%d %b %y')}")

    # ---- Attendance ----
    st.markdown("#### Attendance")
    st.plotly_chart(attendance_figure(period_df, set(log["Match ID"])), use_container_width=True,
                    key=f"ps_att_{player}_{period}")
    st.caption("One bar per match in the period: blue = played, grey = missed.")

    # ---- Match log ----
    st.markdown("#### Match log")
    shown = pd.DataFrame({
        "Date": log["Date"].dt.strftime("%d %b %Y"),
        "Team": log["Team (A/B)"],
        "Score": log["Team Score"].map("{:g}".format) + "-" + log["Opp Score"].map("{:g}".format),
        "Result": log["Result Letter"],
        "Goals": log["Goals Scored"].astype(int),
        "Assists": log["Assists"].astype(int),
        "Own goals": log["Own Goals"].astype(int),
        "Rating": log["Evaluation"],
        "MVP": np.where(log["MVP Award"], "MVP", ""),
    }).iloc[::-1]
    st.dataframe(shown, hide_index=True, use_container_width=True)


# ---------------------------------------------------------------------------
# Tabs: 2027 Season, 2026 Season, All Time, Player Stats, Team Generator
# ---------------------------------------------------------------------------
def fmt(d):
    return d.strftime("%d %B %Y").lstrip("0")


def in_season(season):
    start, end = season
    return lineups_df[(lineups_df["Date"] >= start) & (lineups_df["Date"] <= end)]


tab_2027, tab_2026, tab_all, tab_players, tab_teams = st.tabs(
    ["2027 Season", "2026 Season", "All Time", "Player Stats", "Team Generator"])

with tab_2027:
    render_period(
        in_season(SEASON_2027), "s2027",
        f"Season started on {fmt(SEASON_2027[0])} and will finish on {fmt(SEASON_2027[1])}.",
    )

with tab_2026:
    render_period(
        in_season(SEASON_2026), "s2026",
        f"Season started on {fmt(SEASON_2026[0])} and finished on {fmt(SEASON_2026[1])}.",
        show_best_performers=False,
    )

with tab_all:
    render_period(lineups_df, "all")

with tab_players:
    render_player_stats()

with tab_teams:
    render_team_generator(compute_player_stats(lineups_df, matches_df["MVP"]))

# ---------------------------------------------------------------------------
# Download
# ---------------------------------------------------------------------------
with open(DATA_FILE, "rb") as file:
    st.download_button(
        label="Download Data",
        data=file,
        file_name="data.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
