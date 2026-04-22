"""
Metrics collection and aggregation for the MEV simulation.

Stores per-block snapshots and provides summary statistics used by both
the chart generator and the PDF report.
"""
from __future__ import annotations
from dataclasses import dataclass, field
from typing import Dict, List, Optional
import statistics


@dataclass
class BlockSnapshot:
    """Lightweight per-block record."""
    block_number:     int
    mev_eth:          float          # total MEV extracted this block
    user_loss_eth:    float          # total user value lost this block
    bot_profits:      Dict[str, float]  # bot_name -> profit this block (ETH)
    user_slippages:   List[float]    # per-user-tx actual price impact
    price_usdc:       float          # ETH/USDC price at block end
    price_dai:        float          # ETH/DAI price at block end
    n_user_txs:       int
    n_bot_txs:        int
    sandwich_count:   int
    arb_count:        int
    backrun_count:    int


class MetricsCollector:
    """Accumulates simulation data across all 1 000 blocks."""

    BOT_NAMES = ["SandwichBot", "ArbitrageBot", "BackrunBot"]

    def __init__(self) -> None:
        self.blocks: List[BlockSnapshot] = []
        self._cumulative_profit: Dict[str, float] = {n: 0.0 for n in self.BOT_NAMES}
        self._cumulative_mev: float = 0.0

        # Running lists for fast chart generation
        self.cumulative_mev_series:    List[float] = []
        self.cumulative_bot_series:    Dict[str, List[float]] = {n: [] for n in self.BOT_NAMES}
        self.price_usdc_series:        List[float] = []
        self.price_dai_series:         List[float] = []
        self.all_user_slippages:       List[float] = []   # every executed user-tx
        self.sandwich_block_numbers:   List[int] = []     # blocks with ≥1 sandwich

    def record_block(
        self,
        block_number:   int,
        mev_eth:        float,
        user_loss_eth:  float,
        bot_profits:    Dict[str, float],
        user_slippages: List[float],
        price_usdc:     float,
        price_dai:      float,
        n_user_txs:     int,
        executed_txs:   list,   # List[Transaction]
    ) -> None:
        sandwich_count = sum(1 for t in executed_txs if t.tx_type == "sandwich_front")
        arb_count      = sum(1 for t in executed_txs if t.tx_type == "arbitrage"
                             and not getattr(t, "target_tx_id", None))
        backrun_count  = sum(1 for t in executed_txs
                             if t.tx_type == "backrun"
                             and not getattr(t, "target_tx_id", None) in
                             {t2.tx_id for t2 in executed_txs if t2.tx_type == "backrun"})
        n_bot_txs = sum(1 for t in executed_txs if t.tx_type != "user_swap")

        snap = BlockSnapshot(
            block_number   = block_number,
            mev_eth        = mev_eth,
            user_loss_eth  = user_loss_eth,
            bot_profits    = dict(bot_profits),
            user_slippages = list(user_slippages),
            price_usdc     = price_usdc,
            price_dai      = price_dai,
            n_user_txs     = n_user_txs,
            n_bot_txs      = n_bot_txs,
            sandwich_count = sandwich_count,
            arb_count      = arb_count,
            backrun_count  = backrun_count,
        )
        self.blocks.append(snap)

        # Update cumulative series
        self._cumulative_mev += mev_eth
        self.cumulative_mev_series.append(self._cumulative_mev)

        for bot_name in self.BOT_NAMES:
            self._cumulative_profit[bot_name] += bot_profits.get(bot_name, 0.0)
            self.cumulative_bot_series[bot_name].append(
                self._cumulative_profit[bot_name]
            )

        self.price_usdc_series.append(price_usdc)
        self.price_dai_series.append(price_dai)
        self.all_user_slippages.extend(user_slippages)

        if sandwich_count > 0:
            self.sandwich_block_numbers.append(block_number)

    # ------------------------------------------------------------------ #
    # Summary statistics                                                   #
    # ------------------------------------------------------------------ #

    def total_mev_eth(self) -> float:
        return sum(b.mev_eth for b in self.blocks)

    def total_user_loss_eth(self) -> float:
        return sum(b.user_loss_eth for b in self.blocks)

    def total_bot_profit_eth(self, bot_name: str) -> float:
        return sum(b.bot_profits.get(bot_name, 0.0) for b in self.blocks)

    def mean_user_slippage(self) -> float:
        s = [x for x in self.all_user_slippages if x > 0]
        return statistics.mean(s) if s else 0.0

    def median_user_slippage(self) -> float:
        s = [x for x in self.all_user_slippages if x > 0]
        return statistics.median(s) if s else 0.0

    def p95_user_slippage(self) -> float:
        s = sorted(x for x in self.all_user_slippages if x > 0)
        if not s:
            return 0.0
        idx = int(0.95 * len(s))
        return s[min(idx, len(s) - 1)]

    def bot_win_counts(self) -> Dict[str, int]:
        """Number of blocks where each bot had strictly positive profit."""
        counts: Dict[str, int] = {n: 0 for n in self.BOT_NAMES}
        for b in self.blocks:
            for name in self.BOT_NAMES:
                if b.bot_profits.get(name, 0.0) > 0:
                    counts[name] += 1
        return counts

    def bot_competition_matrix(self) -> Dict[str, List[float]]:
        """Per-block profit matrix for each bot (for heatmap)."""
        return {
            name: [b.bot_profits.get(name, 0.0) for b in self.blocks]
            for name in self.BOT_NAMES
        }

    def summary_table(self) -> List[Dict]:
        """Returns a list of per-bot summary dicts for the report table."""
        rows = []
        for name in self.BOT_NAMES:
            profits = [b.bot_profits.get(name, 0.0) for b in self.blocks]
            nonzero = [p for p in profits if p > 0]
            rows.append({
                "bot":                 name,
                "total_profit_eth":    sum(profits),
                "total_profit_usd":    sum(profits) * 2000,
                "blocks_active":       len(nonzero),
                "avg_profit_eth":      (sum(nonzero) / len(nonzero)) if nonzero else 0.0,
                "max_profit_eth":      max(profits) if profits else 0.0,
            })
        return rows

    def price_range(self) -> tuple:
        """(min_price, max_price) for ETH/USDC across all blocks."""
        if not self.price_usdc_series:
            return (0, 0)
        return (min(self.price_usdc_series), max(self.price_usdc_series))

    def total_blocks_with_sandwich(self) -> int:
        return sum(1 for b in self.blocks if b.sandwich_count > 0)

    def total_blocks_with_arb(self) -> int:
        return sum(1 for b in self.blocks if b.arb_count > 0)

    def total_blocks_with_backrun(self) -> int:
        return sum(1 for b in self.blocks if b.backrun_count > 0)
