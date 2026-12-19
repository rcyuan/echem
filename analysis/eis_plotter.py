#!/usr/bin/env python3
"""Plot one EIS session: |Z| and phase stacked, channels colored by group.

Each session folder holds the channel CSVs plus a *_settings.json. The JSON's
"channel_map" field names a tab in channel_mappings.xlsx (project root); that
tab says which site and group each mux channel is. Any measured channel with no
site in the map is drawn in grey as "no site".

Usage (from the project root, echem/analysis):
    python eis_plotter.py data/W306-D01/W306-D01_2026-11-02_O2-plasma-t10
    python eis_plotter.py data/W306-D01/*/            # one figure per session
    python eis_plotter.py SESSION --channel-map FLEX-LRG_BGA_Gamry   # override / not-yet-renamed data
    python eis_plotter.py                              # pick a folder in a dialog

Or from python / a notebook:
    from eis_plotter import plot_session
    fig = plot_session("data/W306-D01/...")
"""
import argparse
import csv
import json
import re
from pathlib import Path

import openpyxl
import plotly.graph_objects as go
from plotly.subplots import make_subplots

from eis_parser import parse_eis_file 

PROJECT_ROOT = Path(__file__).resolve().parent

# ---------------------------------------------------------------- settings
CHANNEL_MAPS = PROJECT_ROOT / "channel_mappings.xlsx"   # or a folder of <map name>.csv files
SITE_PREFIX = "E"           # a purely numeric site label 3 is shown as "E3"

# Axis ranges. Log axis range is in decades ([2, 9] = 1e2 to 1e9 Ω). None = autoscale.
MAG_RANGE = [2, 9]
PHASE_RANGE = [-90, 0]
PHASE_DTICK = 15

FIG_WIDTH, FIG_HEIGHT = 1500, 1300

# Group colors are handed out in the order groups first appear in the channel map,
# so the same design gets the same colors whichever connection chain was used.
# Validated categorical palette (colorblind-checked in this order); grey is reserved
# for channels with no site.
GROUP_COLORS = ["#1a67da", "#eb6834", "#71c0f5", "#eda100",
                "#fd9ec2", "#00B500", "#46f354", "#e34948"]
NO_SITE_COLOR = "#8c8c8c"
NO_SITE_GROUP = "no site"

CHANNEL_RE = re.compile(r"_(?:ch)?(\d{2})\.csv$", re.IGNORECASE)


# ---------------------------------------------------------------- channel maps
def _cell(v):
    return "" if v is None else str(v).strip()


def _site_label(v):
    s = _cell(v)
    try:
        f = float(s)
        if f.is_integer():
            return f"{SITE_PREFIX}{int(f)}"
    except ValueError:
        pass
    return s


def load_channel_map(name, source=CHANNEL_MAPS):
    """Read one channel map.

    Rows above the header are free-text notes. The header row is the first row
    containing both 'site' and 'mux_ch'; 'group' is optional. All other columns
    are ignored. A blank or '-' mux_ch means that site wasn't measured.

    Returns (channels, group_order):
        channels:    {mux_ch: (site, group)}
        group_order: groups in order of first appearance (measured or not)
    """
    source = Path(source)
    if source.suffix.lower() in (".xlsx", ".xlsm"):
        wb = openpyxl.load_workbook(source, read_only=True, data_only=True)
        if name not in wb.sheetnames:
            raise KeyError(f"No tab '{name}' in {source.name}. Tabs are: {wb.sheetnames}")
        rows = [[_cell(c) for c in r] for r in wb[name].iter_rows(values_only=True)]
    else:
        with open(source / f"{name}.csv", newline="", encoding="utf-8-sig") as f:
            rows = [[_cell(c) for c in r] for r in csv.reader(f)]

    try:
        h = next(i for i, r in enumerate(rows) if "site" in r and "mux_ch" in r)
    except StopIteration:
        raise ValueError(f"Channel map '{name}': no header row with both 'site' and 'mux_ch'")
    header = rows[h]
    i_site, i_ch = header.index("site"), header.index("mux_ch")
    i_group = header.index("group") if "group" in header else None

    channels, group_order = {}, []
    for r in rows[h + 1:]:
        r = r + [""] * (len(header) - len(r))
        if not r[i_site]:
            continue
        group = r[i_group] if i_group is not None and r[i_group] else "sites"
        if group not in group_order:
            group_order.append(group)
        if r[i_ch] in ("", "-"):
            continue
        ch = int(float(r[i_ch]))
        if ch in channels:
            raise ValueError(f"Channel map '{name}': mux_ch {ch} appears twice")
        channels[ch] = (_site_label(r[i_site]), group)
    return channels, group_order


# ---------------------------------------------------------------- sessions
def find_channel_files(folder):
    """{mux_ch: csv path} for every channel CSV in the folder."""
    files = {}
    for f in sorted(Path(folder).glob("*.csv")):
        m = CHANNEL_RE.search(f.name)
        if m:
            files[int(m.group(1))] = f
    return files


def read_settings(folder):
    jsons = sorted(Path(folder).glob("*_settings.json"))
    if len(jsons) != 1:
        print(f"  ! expected one *_settings.json in {Path(folder).name}, found {len(jsons)}")
        return {}
    return json.loads(jsons[0].read_text())


def _natural_key(s):
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", s or "")]


def load_session(folder, channel_map=None, maps_source=CHANNEL_MAPS):
    """Load a session folder into a list of channel records, sorted for plotting.

    Each record: dict(ch, site, group, label, freq, zmag, phase).
    channel_map overrides the map named in the session JSON.
    """
    folder = Path(folder)
    settings = read_settings(folder)
    map_name = channel_map or settings.get("channel_map")

    if map_name:
        mapping, group_order = load_channel_map(map_name, maps_source)
    else:
        print(f"  ! {folder.name}: no channel_map in JSON and none given; channels shown unmapped")
        mapping, group_order = {}, []

    records = []
    for ch, path in find_channel_files(folder).items():
        try:
            df = parse_eis_file(str(path))
        except Exception as e:  # keep going if one file is bad
            print(f"  ✗ {path.name}: {e}")
            continue
        site, group = mapping.get(ch, (None, NO_SITE_GROUP if map_name else "unmapped"))
        label = f"{site} (ch{ch:02d})" if site else f"ch{ch:02d}" + (" (no site)" if map_name else "")
        records.append(dict(
            ch=ch, site=site, group=group, label=label,
            freq=list(df["frequency_hz"]),
            zmag=list(df["z_magnitude_ohm"]),
            phase=list(df["phase_deg"]),
        ))

    order = {g: i for i, g in enumerate(group_order)}
    records.sort(key=lambda r: (order.get(r["group"], len(order)),
                                _natural_key(r["site"]), r["ch"]))
    return dict(name=folder.name, map_name=map_name, group_order=group_order,
                records=records, mapping=mapping)

# ---------------------------------------------------------------- plotting
def _style(session):
    """color per group"""
    groups = list(session["group_order"])
    for r in session["records"]:
        if r["group"] not in groups and r["group"] != NO_SITE_GROUP:
            groups.append(r["group"])
    if len(groups) > len(GROUP_COLORS):
        print(f"  ! {len(groups)} groups but {len(GROUP_COLORS)} colors; some groups share a color ")
    style = {g: (GROUP_COLORS[i % len(GROUP_COLORS)])
             for i, g in enumerate(groups)}
    style[NO_SITE_GROUP] = (NO_SITE_COLOR)
    return style


def make_figure(session):
    style = _style(session)
    fig = make_subplots(rows=2, cols=1, shared_xaxes=True, vertical_spacing=0.06)

    trace_groups = []      # group of each trace, for the group buttons
    seen_groups = set()
    for r in session["records"]:
        if session["map_name"] is None:     # no map: give each channel its own color
            i = r["ch"]
            color = GROUP_COLORS[i % len(GROUP_COLORS)]
        else:
            color = style[r["group"]]
        legendgroup = f"ch{r['ch']:02d}"    # links |Z| and phase traces of one channel
        title = None
        if r["group"] not in seen_groups:   # group heading above its first channel
            seen_groups.add(r["group"])
            title = dict(text=f"<b>{r['group']}</b>")
        common = dict(
            x=r["freq"], mode="markers+lines", name=r["label"],
            legendgroup=legendgroup,
            line=dict(color=color, width=1.5),
            marker=dict(color=color, symbol='circle', size=6),
        )
        fig.add_trace(go.Scatter(
            y=r["zmag"], showlegend=True,
            legendgrouptitle=title,
            hovertemplate=(f"<b>{r['label']}</b>  {r['group']}<br>"
                           "%{x:.3s} Hz<br>|Z| %{y:.3s}Ω<extra></extra>"),
            **common), row=1, col=1)
        fig.add_trace(go.Scatter(
            y=r["phase"], showlegend=False,
            hovertemplate=(f"<b>{r['label']}</b>  {r['group']}<br>"
                           "%{x:.3s} Hz<br>phase %{y:.1f}°<extra></extra>"),
            **common), row=2, col=1)
        trace_groups += [r["group"], r["group"]]

    axis = dict(showline=True, linewidth=1.5, linecolor="black", mirror=True,
                ticks="outside", ticklen=5, showgrid=True, gridcolor="#e6e6e6",
                minor=dict(ticks="outside", ticklen=3, showgrid=False))
    fig.update_xaxes(type="log", **axis)
    fig.update_xaxes(showticklabels=True, row=1, col=1)     # frequency numbers under |Z| too
    fig.update_xaxes(title_text="Frequency (Hz)", row=2, col=1)
    fig.update_yaxes(type="log", title_text="|Z| (Ω)", range=MAG_RANGE, **axis, row=1, col=1)
    fig.update_yaxes(title_text="Phase (°)", range=PHASE_RANGE, dtick=PHASE_DTICK,
                     **axis, row=2, col=1)

    # One on/off toggle button per group, in a row between the title and the plot.
    # Each button is its own single-button menu: click once to hide the group
    # (it stays greyed out in the legend), click again to show it.
    margin = dict(l=80, r=220, t=100, b=70)
    plot_px = FIG_WIDTH - margin["l"] - margin["r"]
    menus, x = [], 0.0
    for g in dict.fromkeys(trace_groups):
        idx = [i for i, tg in enumerate(trace_groups) if tg == g]
        menus.append(dict(
            type="buttons", showactive=False, active=0,
            x=x, y=1.01, xanchor="left", yanchor="bottom", pad=dict(t=0, r=0),
            buttons=[dict(label=g, method="restyle",
                          args=[{"visible": True}, idx],
                          args2=[{"visible": "legendonly"}, idx])],
        ))
        x += (7.5 * len(g) + 34) / plot_px     # rough button width, as a fraction of the plot

    fig.update_layout(
        title=dict(text=f"{session['name']}<br>",
                   y=0.97, yanchor="top"),
        width=FIG_WIDTH, height=FIG_HEIGHT, autosize=False,
        plot_bgcolor="white", hovermode="closest",
        legend=dict(groupclick="togglegroup", tracegroupgap=2,
                    x=1.02, y=1, xanchor="left", yanchor="top"),
        updatemenus=menus,
        margin=margin,
    )
    return fig


def plot_session(folder, channel_map=None, maps_source=CHANNEL_MAPS, show=True, save=True):
    folder = Path(folder).resolve()
    session = load_session(folder, channel_map, maps_source)
    fig = make_figure(session)
    config = {"toImageButtonOptions": dict(
        format="png", filename=session["name"],
        width=FIG_WIDTH, height=FIG_HEIGHT, scale=2)}
    if save or show:
        out = folder / f"{session['name']}.html"
        fig.write_html(out, config=config, auto_open=show)
        print(f"  saved {out}")
    return fig


# ---------------------------------------------------------------- command line
def _pick_folder():
    import tkinter as tk
    from tkinter import filedialog
    root = tk.Tk()
    root.withdraw()
    folder = filedialog.askdirectory(title="Select an EIS session folder",
                                     initialdir=PROJECT_ROOT / "data")
    root.destroy()
    return folder


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folders", nargs="*", type=Path, help="session folder(s); none = pick in a dialog")
    ap.add_argument("--channel-map", help="override the channel map named in the session JSON")
    ap.add_argument("--maps", type=Path, default=CHANNEL_MAPS, help="channel map workbook or CSV folder")
    args = ap.parse_args(argv)

    folders = args.folders or [p for p in [_pick_folder()] if p]
    if not folders:
        print("No folder selected.")
        return
    for folder in folders:
        if Path(folder).is_dir():
            plot_session(folder, args.channel_map, args.maps)
        else:
            print(f"Not a folder: {folder}")


if __name__ == "__main__":
    main()