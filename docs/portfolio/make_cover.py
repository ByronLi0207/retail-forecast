# /// script
# requires-python = ">=3.11,<3.13"
# dependencies = ["matplotlib==3.10.8"]
# ///
"""Draw historical weekly prediction interval coverage from the public benchmark."""

from csv import DictReader
from pathlib import Path

import figure_style as style


ROOT = Path(__file__).resolve().parents[2]
SOURCE = Path("deliverables/forecast-metrics.csv")
SEGMENTS = (
    ("all", "Overall"),
    ("high_volume", "High volume"),
    ("long_tail", "Long tail"),
    ("intermittent", "Intermittent"),
)


def main():
    # Use bundled faces so the title keeps its bold weight across platforms.
    style.SANS = "DejaVu Sans"
    style.SERIF = "DejaVu Serif"

    with (ROOT / SOURCE).open(encoding="utf-8", newline="") as file:
        results = {
            row["segment"]: row
            for row in DictReader(file)
            if row["model"] == "exponential_smoothing"
        }

    overall = results["all"]
    count = int(overall["n_intervals"])
    nominal = 100 * float(overall["target_coverage"])
    positions = [0, 1.4, 2.4, 3.4]
    coverage = [100 * float(results[key]["coverage"]) for key, _ in SEGMENTS]

    fig, ax = style.new_figure(
        title=f"Forecast intervals covered {coverage[0]:.1f}% of held-out sales observations.",
        subtitle=f"Percent of {count:,} held-out weekly SKU observations within the intervals",
        title_chars=38,
    )
    ax.set_xticks(range(88, 93), [f"{tick}%" for tick in range(88, 93)])
    ax.set_xlim(88, 92)
    ax.set_yticks(positions, [label for _, label in SEGMENTS])
    ax.set_ylim(4.0, -0.9)
    ax.tick_params(axis="y", labelsize=11.5, colors=style.COLORS["ink"], pad=10)
    ax.axvline(nominal, color=style.COLORS["ink"], linewidth=0.8, zorder=2)
    ax.annotate(
        f"{nominal:.0f}% nominal target", (nominal, -0.65), xytext=(8, 0),
        textcoords="offset points", va="center", family=style.SANS, color=style.COLORS["ink"],
    )

    for (key, _), value, position in zip(SEGMENTS, coverage, positions):
        color = "main" if key == "all" else "muted"
        ax.scatter(value, position, s=90, color=style.COLORS[color], zorder=3)
        left = value < nominal
        ax.annotate(
            f"{value:.1f}%", (value, position), xytext=(-9 if left else 9, 0),
            textcoords="offset points", ha="right" if left else "left", va="center",
            family=style.SANS, fontsize=11.5, color=style.COLORS["ink"],
        )

    style.finish(
        fig,
        note="Exponential smoothing on the historical public benchmark.",
        source=SOURCE.as_posix(),
        credit="ByronLi0207/retail-forecast",
        path=Path(__file__).resolve().with_name("cover.png"),
    )


if __name__ == "__main__":
    main()
