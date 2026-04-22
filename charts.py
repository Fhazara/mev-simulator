"""
Chart generation for the MEV simulation.

Produces four publication-quality figures saved to output/:
  1. cumulative_mev.png      – Cumulative profit per bot over 1 000 blocks
  2. slippage_distribution.png – User slippage histogram
  3. eth_usdc_price.png       – ETH/USDC price path with sandwich markers
  4. bot_competition_heatmap.png – Per-block profit heatmap for all bots
"""
from __future__ import annotations
import os
import numpy as np
import matplotlib
matplotlib.use("Agg")   # non-interactive backend for headless runs
import matplotlib.pyplot as plt
import matplotlib.ticker as mticker
from matplotlib.colors import LogNorm
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from metrics import MetricsCollector

OUTPUT_DIR = os.path.join(os.path.dirname(__file__), "output")

# Style
PALETTE = {
    "SandwichBot":  "#e74c3c",   # red
    "ArbitrageBot": "#2ecc71",   # green
    "BackrunBot":   "#3498db",   # blue
    "user_loss":    "#f39c12",   # orange
    "price":        "#8e44ad",   # purple
    "sandwich_mark":"#e74c3c",
}
plt.rcParams.update({
    "figure.dpi":        150,
    "font.family":       "sans-serif",
    "axes.spines.top":   False,
    "axes.spines.right": False,
    "axes.grid":         True,
    "grid.alpha":        0.3,
    "grid.linestyle":    "--",
})


def _ensure_output_dir() -> None:
    os.makedirs(OUTPUT_DIR, exist_ok=True)


# ---------------------------------------------------------------------------
# Chart 1 – Cumulative MEV per strategy
# ---------------------------------------------------------------------------

def plot_cumulative_mev(metrics: "MetricsCollector") -> str:
    _ensure_output_dir()
    fig, ax = plt.subplots(figsize=(10, 5))

    blocks = list(range(1, len(metrics.blocks) + 1))

    for bot_name in metrics.BOT_NAMES:
        series = metrics.cumulative_bot_series[bot_name]
        # Convert ETH to USD (×2000)
        usd_series = [v * 2000 for v in series]
        ax.plot(blocks, usd_series,
                label=bot_name,
                color=PALETTE[bot_name],
                linewidth=1.8, alpha=0.9)

    ax.set_title("Cumulative MEV Extracted per Strategy", fontsize=14, fontweight="bold")
    ax.set_xlabel("Block Number")
    ax.set_ylabel("Cumulative Profit (USD)")
    ax.legend(loc="upper left", framealpha=0.8)
    ax.yaxis.set_major_formatter(mticker.FuncFormatter(lambda x, _: f"${x:,.0f}"))

    plt.tight_layout()
    path = os.path.join(OUTPUT_DIR, "cumulative_mev.png")
    fig.savefig(path, bbox_inches="tight")
    plt.close(fig)
    return path


# ---------------------------------------------------------------------------
# Chart 2 – User slippage distribution
# ---------------------------------------------------------------------------

def plot_slippage_distribution(metrics: "MetricsCollector") -> str:
    _ensure_output_dir()
    slippages_pct = [s * 100 for s in metrics.all_user_slippages if s >= 0]

    fig, ax = plt.subplots(figsize=(9, 5))

    # Cap display at 15% for readability; note overflow count
    cap = 15.0
    overflow = sum(1 for s in slippages_pct if s > cap)
    clipped   = [min(s, cap) for s in slippages_pct]

    ax.hist(clipped, bins=80, color=PALETTE["user_loss"], edgecolor="white",
            linewidth=0.3, alpha=0.85, label="User swaps")

    mean_s = np.mean(slippages_pct) if slippages_pct else 0
    med_s  = np.median(slippages_pct) if slippages_pct else 0
    ax.axvline(mean_s, color="#c0392b", linestyle="--", linewidth=1.5,
               label=f"Mean {mean_s:.2f}%")
    ax.axvline(med_s,  color="#27ae60", linestyle=":",  linewidth=1.5,
               label=f"Median {med_s:.2f}%")

    if overflow > 0:
        ax.annotate(f"{overflow} txs > {cap}% (clipped)",
                    xy=(cap, ax.get_ylim()[1] * 0.7),
                    xytext=(cap - 4, ax.get_ylim()[1] * 0.8),
                    fontsize=9, color="#7f8c8d",
                    arrowprops=dict(arrowstyle="->", color="#7f8c8d"))

    ax.set_title("User Slippage Distribution (All Blocks)", fontsize=14, fontweight="bold")
    ax.set_xlabel("Price Impact (%)")
    ax.set_ylabel("Number of Transactions")
    ax.legend(framealpha=0.8)
    plt.tight_layout()

    path = os.path.join(OUTPUT_DIR, "slippage_distribution.png")
    fig.savefig(path, bbox_inches="tight")
    plt.close(fig)
    return path


# ---------------------------------------------------------------------------
# Chart 3 – ETH/USDC price path with sandwich markers
# ---------------------------------------------------------------------------

def plot_price_path(metrics: "MetricsCollector") -> str:
    _ensure_output_dir()
    blocks = list(range(1, len(metrics.blocks) + 1))
    prices = metrics.price_usdc_series

    fig, ax = plt.subplots(figsize=(12, 5))

    ax.plot(blocks, prices, color=PALETTE["price"],
            linewidth=1.2, alpha=0.85, label="ETH/USDC spot price")

    # Mark sandwich blocks
    sandwich_blocks = metrics.sandwich_block_numbers
    if sandwich_blocks:
        sw_prices = [prices[b - 1] for b in sandwich_blocks if b - 1 < len(prices)]
        sw_xs     = [b for b in sandwich_blocks if b - 1 < len(prices)]
        ax.scatter(sw_xs, sw_prices,
                   color=PALETTE["sandwich_mark"],
                   s=12, zorder=5, alpha=0.7,
                   label=f"Sandwich attack ({len(sw_xs)} blocks)")

    ax.set_title("ETH/USDC Price Path with Sandwich Attack Markers",
                 fontsize=14, fontweight="bold")
    ax.set_xlabel("Block Number")
    ax.set_ylabel("ETH Price (USDC)")
    ax.legend(framealpha=0.8)
    ax.yaxis.set_major_formatter(mticker.FuncFormatter(lambda x, _: f"${x:,.0f}"))

    plt.tight_layout()
    path = os.path.join(OUTPUT_DIR, "eth_usdc_price.png")
    fig.savefig(path, bbox_inches="tight")
    plt.close(fig)
    return path


# ---------------------------------------------------------------------------
# Chart 4 – Bot competition heatmap
# ---------------------------------------------------------------------------

def plot_competition_heatmap(metrics: "MetricsCollector") -> str:
    _ensure_output_dir()
    matrix_data = metrics.bot_competition_matrix()
    bot_names   = list(matrix_data.keys())
    n_blocks    = len(metrics.blocks)

    # Aggregate into 50-block windows for readability
    window = max(1, n_blocks // 100)
    n_windows = n_blocks // window

    agg = np.zeros((len(bot_names), n_windows))
    for i, name in enumerate(bot_names):
        series = np.array(matrix_data[name])
        for w in range(n_windows):
            start = w * window
            end   = start + window
            agg[i, w] = np.sum(series[start:end]) * 2000   # convert to USD

    # Replace zeros with small value for log-norm (avoid log(0))
    agg_plot = np.where(agg > 0, agg, np.nan)

    fig, ax = plt.subplots(figsize=(14, 4))
    cmap = plt.cm.YlOrRd.copy()
    cmap.set_bad("white")   # NaN (zero) → white

    vmin = np.nanmin(agg_plot[agg_plot > 0]) if np.any(agg_plot > 0) else 1
    vmax = np.nanmax(agg_plot) if np.any(~np.isnan(agg_plot)) else 1
    if vmin <= 0: vmin = 0.01
    if vmax <= vmin: vmax = vmin + 1

    im = ax.imshow(
        agg_plot,
        aspect="auto",
        cmap=cmap,
        norm=LogNorm(vmin=vmin, vmax=vmax),
        interpolation="nearest",
    )

    ax.set_yticks(range(len(bot_names)))
    ax.set_yticklabels(bot_names, fontsize=10)
    ax.set_xlabel(f"Block Window ({window} blocks each)")
    ax.set_title("MEV Bot Competition Heatmap (Profit USD, log scale)",
                 fontsize=13, fontweight="bold")

    # Add x-axis labels
    n_labels = min(10, n_windows)
    step = max(1, n_windows // n_labels)
    xtick_pos = list(range(0, n_windows, step))
    ax.set_xticks(xtick_pos)
    ax.set_xticklabels([str(p * window + 1) for p in xtick_pos], rotation=45, fontsize=8)

    cbar = fig.colorbar(im, ax=ax, shrink=0.8, pad=0.02)
    cbar.set_label("Profit (USD, log scale)", fontsize=9)

    plt.tight_layout()
    path = os.path.join(OUTPUT_DIR, "bot_competition_heatmap.png")
    fig.savefig(path, bbox_inches="tight")
    plt.close(fig)
    return path


# ---------------------------------------------------------------------------
# Master function
# ---------------------------------------------------------------------------

def generate_all_charts(metrics: "MetricsCollector") -> Dict[str, str]:
    """Generate all four charts. Returns dict of name -> file path."""
    from typing import Dict
    paths = {
        "cumulative_mev":         plot_cumulative_mev(metrics),
        "slippage_distribution":  plot_slippage_distribution(metrics),
        "eth_usdc_price":         plot_price_path(metrics),
        "bot_competition_heatmap":plot_competition_heatmap(metrics),
    }
    return paths
