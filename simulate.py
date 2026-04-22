#!/usr/bin/env python3
"""
MEV Simulator — main entry point.

Run:
    python3 simulate.py

Simulates 1 000 Ethereum-style blocks, each with 10–50 naive user
transactions and three competing MEV bots.  Produces:
  output/cumulative_mev.png
  output/slippage_distribution.png
  output/eth_usdc_price.png
  output/bot_competition_heatmap.png
  output/mev_report.pdf
"""
from __future__ import annotations
import os
import sys
import random
import time
from collections import defaultdict

# ── Ensure project root is on sys.path for bot subpackage imports ────────────
PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import numpy as np

from amm           import ConstantProductAMM
from mempool        import Mempool
from naive_user     import NaiveUser
from block_builder  import BlockBuilder
from metrics        import MetricsCollector
import charts
import report
from bots           import SandwichBot, ArbitrageBot, BackrunBot

# ── Simulation parameters ────────────────────────────────────────────────────
N_BLOCKS      = 1_000
MIN_TXS_BLOCK = 10
MAX_TXS_BLOCK = 50
RANDOM_SEED   = 42
ETH_PRICE_USD = 2_000.0


# ── Helpers ───────────────────────────────────────────────────────────────────

def _portfolio_value_eth(bot, eth_price: float) -> float:
    """Bot portfolio value denominated in ETH."""
    return (bot.eth_balance
            + bot.usdc_balance / eth_price
            + bot.dai_balance  / eth_price)


def _print_header() -> None:
    w = 65
    print("=" * w)
    print("  MEV Simulator".center(w))
    print("  Ethereum AMM · Uniswap v2 · 1 000 Blocks".center(w))
    print("=" * w)
    print()


def _print_block_progress(
    block_num: int,
    n_user: int,
    n_bot: int,
    mev_eth: float,
    price_usdc: float,
) -> None:
    bar_len  = 20
    progress = block_num / N_BLOCKS
    filled   = int(bar_len * progress)
    bar      = "█" * filled + "░" * (bar_len - filled)
    print(
        f"  [{bar}] Block {block_num:4d}  "
        f"user={n_user:2d}  bot={n_bot:2d}  "
        f"mev={mev_eth*ETH_PRICE_USD:7.2f}$  "
        f"ETH/USDC={price_usdc:.2f}",
        end="\r",
    )


def _print_summary(metrics: MetricsCollector, bots: list, elapsed: float) -> None:
    w = 65
    print("\n")
    print("=" * w)
    print("  SIMULATION COMPLETE".center(w))
    print("=" * w)
    print(f"\n  Runtime: {elapsed:.1f}s   |   Blocks: {len(metrics.blocks):,}")
    total_user = sum(b.n_user_txs for b in metrics.blocks)
    print(f"  User txs: {total_user:,}   |   MEV: ${metrics.total_mev_eth()*ETH_PRICE_USD:,.0f}")
    print(f"  User value lost: ${metrics.total_user_loss_eth()*ETH_PRICE_USD:,.0f}")
    print(f"  Mean user slippage: {metrics.mean_user_slippage()*100:.3f}%")
    print()
    print("  Per-Bot Results")
    print("  " + "-" * 61)
    hdr = f"  {'Bot':<15} {'Profit USD':>12} {'Active blks':>11} {'Avg/blk':>10} {'Cap rate':>9}"
    print(hdr)
    print("  " + "-" * 61)
    for row in metrics.summary_table():
        wins = metrics.bot_win_counts().get(row["bot"], 0)
        cap  = next((b.capture_rate for b in bots if b.name == row["bot"]), 0.0)
        print(
            f"  {row['bot']:<15} "
            f"${row['total_profit_usd']:>11,.0f} "
            f"{wins:>11,} "
            f"${row['avg_profit_eth']*ETH_PRICE_USD:>9,.2f} "
            f"{cap*100:>8.1f}%"
        )
    print("  " + "-" * 61)
    print()
    print("  Output files:")
    for f in sorted(os.listdir(os.path.join(PROJECT_ROOT, "output"))):
        print(f"    output/{f}")
    print()


# ── Core execution ────────────────────────────────────────────────────────────

def execute_block(
    ordered_txs: list,
    pools: dict,
    bots: list,
    block_number: int,
) -> dict:
    """
    Execute a pre-ordered list of transactions against the live pool states.
    Returns per-block telemetry.

    Handles:
      - Arbitrage / backrun leg2 whose input = output of leg1
      - Bot balance updates (debit/credit)
      - Slippage computation vs no-MEV baseline
    """
    ETH_PRICE = ETH_PRICE_USD

    bot_lookup  = {b.name: b for b in bots}
    tx_outputs: dict = {}   # tx_id -> amount_out (for linked transactions)

    executed, reverted = [], []
    user_slippages: list = []
    user_loss_eth:  float = 0.0

    # Snapshot bot portfolios before block starts
    bot_eth_before = {
        b.name: _portfolio_value_eth(b, pools["ETH/USDC"].get_price())
        for b in bots
    }

    for tx in ordered_txs:
        pool = pools.get(tx.pool_name)
        if pool is None:
            tx.reverted      = True
            tx.revert_reason = f"Unknown pool: {tx.pool_name}"
            reverted.append(tx)
            continue

        # Linked leg2: use actual output of its predecessor
        amount_in = tx.amount_in
        if tx.target_tx_id and tx.target_tx_id in tx_outputs:
            if tx.tx_type in ("arbitrage", "backrun"):
                amount_in = tx_outputs[tx.target_tx_id]

        try:
            amount_out, price_impact = pool.swap(
                amount_in,
                tx.token_in,
                min_amount_out=tx.min_amount_out,
            )
        except (ValueError, ZeroDivisionError) as e:
            tx.reverted      = True
            tx.revert_reason = str(e)
            reverted.append(tx)
            continue

        tx.amount_out   = amount_out
        tx.price_impact = price_impact
        tx.executed     = True
        tx.block_number = block_number
        tx_outputs[tx.tx_id] = amount_out

        # ── Bot balance updates ────────────────────────────────────────────
        bot = bot_lookup.get(tx.sender)
        if bot is not None:
            bot.debit(tx.token_in,  amount_in)
            bot.credit(tx.token_out, amount_out)
            gas_eth = tx.gas_cost_eth
            bot.debit("ETH", gas_eth)
            bot.total_gas_spent_eth += gas_eth

        # ── User slippage ──────────────────────────────────────────────────
        if tx.tx_type == "user_swap":
            user_slippages.append(price_impact)

        executed.append(tx)

    # ── Compute per-bot block profits ──────────────────────────────────────
    current_eth_price = pools["ETH/USDC"].get_price()
    bot_profits: dict = {}
    for bot in bots:
        value_after  = _portfolio_value_eth(bot, current_eth_price)
        value_before = bot_eth_before[bot.name]
        block_profit = max(0.0, value_after - value_before)   # can be negative
        bot_profits[bot.name] = block_profit
        bot.total_profit_eth += block_profit

    # ── User value lost (vs no-MEV ideal) ─────────────────────────────────
    # Use mean excess slippage vs baseline 0.3% fee-only slippage
    FEE_ONLY_IMPACT = 0.003
    for s in user_slippages:
        excess = max(0.0, s - FEE_ONLY_IMPACT)
        # Convert to ETH: need per-tx trade size, approximate via mean
        user_loss_eth += excess * 0.5   # rough: 0.5 ETH mean trade size

    total_mev = sum(bot_profits.values())

    return {
        "executed":       executed,
        "reverted":       reverted,
        "user_slippages": user_slippages,
        "user_loss_eth":  user_loss_eth,
        "bot_profits":    bot_profits,
        "total_mev_eth":  total_mev,
        "n_user_txs":     sum(1 for t in executed if t.tx_type == "user_swap"),
        "n_bot_txs":      sum(1 for t in executed if t.tx_type != "user_swap"),
    }


# ── Main ───────────────────────────────────────────────────────────────────────

def main() -> None:
    _print_header()
    t_start = time.time()

    random.seed(RANDOM_SEED)
    np.random.seed(RANDOM_SEED)

    # ── Initialise pools ───────────────────────────────────────────────────
    eth_usdc = ConstantProductAMM("ETH/USDC", reserve_eth=1_000.0,
                                  reserve_token=2_000_000.0, token_name="USDC")
    eth_dai  = ConstantProductAMM("ETH/DAI",  reserve_eth=1_000.0,
                                  reserve_token=2_000_000.0, token_name="DAI")
    pools = {"ETH/USDC": eth_usdc, "ETH/DAI": eth_dai}

    # ── Initialise actors ──────────────────────────────────────────────────
    sandwich_bot  = SandwichBot(eth_balance=100,  usdc_balance=500_000, dai_balance=500_000)
    arb_bot       = ArbitrageBot(eth_balance=50,  usdc_balance=300_000, dai_balance=300_000)
    backrun_bot   = BackrunBot(eth_balance=200, usdc_balance=200_000, dai_balance=200_000)
    bots          = [sandwich_bot, arb_bot, backrun_bot]

    user_gen     = NaiveUser(seed=RANDOM_SEED)
    block_builder = BlockBuilder()
    metrics       = MetricsCollector()
    mempool       = Mempool()

    print(f"  Pools initialised  ETH/USDC @ {eth_usdc.get_price():.0f}  "
          f"ETH/DAI @ {eth_dai.get_price():.0f}")
    print(f"  Bots: {[b.name for b in bots]}")
    print(f"  Running {N_BLOCKS:,} blocks…\n")

    # ── Main simulation loop ───────────────────────────────────────────────
    for block_num in range(1, N_BLOCKS + 1):
        # Record end-of-last-block price
        eth_usdc.record_price(block_num)
        eth_dai.record_price(block_num)

        # 1. Generate user transactions
        n_user_txs = random.randint(MIN_TXS_BLOCK, MAX_TXS_BLOCK)
        user_txs   = user_gen.generate_block_transactions(block_num, n_user_txs)

        # 2. Bots analyse mempool
        bot_txs = []
        for bot in bots:
            try:
                proposed = bot.analyze_mempool(user_txs, pools, block_num)
                bot_txs.extend(proposed)
                if proposed:
                    # Count only the "first leg" of each bundle as a captured opportunity.
                    # sandwich_front: first tx in a sandwich pair (no target is a bot tx)
                    # arbitrage leg1: target_tx_id is None (not linked to another bot tx)
                    # backrun leg1:   target_tx_id is a user tx (not a bot tx)
                    user_tx_ids = {t.tx_id for t in user_txs}
                    bot.opportunities_captured += sum(
                        1 for t in proposed
                        if (t.tx_type == "sandwich_front")
                        or (t.tx_type == "arbitrage" and t.target_tx_id is None)
                        or (t.tx_type == "backrun"   and t.target_tx_id in user_tx_ids)
                    )
            except Exception as e:
                # Never let a bot crash the simulation
                pass

        # 3. Build block (order transactions)
        ordered_txs = block_builder._order_transactions(user_txs, bot_txs)

        # 4. Execute block
        block_result = execute_block(ordered_txs, pools, bots, block_num)

        # 5. Record metrics
        all_exec  = block_result["executed"]
        sandwich_count = sum(1 for t in all_exec if t.tx_type == "sandwich_front")
        if sandwich_count:
            eth_usdc.sandwich_blocks.append(block_num)

        metrics.record_block(
            block_number   = block_num,
            mev_eth        = block_result["total_mev_eth"],
            user_loss_eth  = block_result["user_loss_eth"],
            bot_profits    = block_result["bot_profits"],
            user_slippages = block_result["user_slippages"],
            price_usdc     = eth_usdc.get_price(),
            price_dai      = eth_dai.get_price(),
            n_user_txs     = block_result["n_user_txs"],
            executed_txs   = all_exec,
        )

        # 6. Progress display
        if block_num % 10 == 0 or block_num == 1:
            _print_block_progress(
                block_num,
                block_result["n_user_txs"],
                block_result["n_bot_txs"],
                block_result["total_mev_eth"],
                eth_usdc.get_price(),
            )

        # Append per-bot win flags for tracking
        for bot in bots:
            p = block_result["bot_profits"].get(bot.name, 0.0)
            bot.wins_per_block.append(p)
            bot.profit_per_block.append(bot.total_profit_eth)

    print()  # newline after progress bar

    # ── Generate charts ────────────────────────────────────────────────────
    print("\n  Generating charts…")
    chart_paths = charts.generate_all_charts(metrics)
    for name, path in chart_paths.items():
        print(f"    {name}: {path}")

    # ── Generate PDF report ────────────────────────────────────────────────
    print("\n  Generating PDF report…")
    pdf_path = report.generate_pdf_report(
        metrics              = metrics,
        chart_paths          = chart_paths,
        bots                 = bots,
        final_price_usdc     = eth_usdc.get_price(),
        initial_price_usdc   = 2_000.0,
    )
    print(f"    report: {pdf_path}")

    # ── Print summary ──────────────────────────────────────────────────────
    elapsed = time.time() - t_start
    _print_summary(metrics, bots, elapsed)


if __name__ == "__main__":
    main()
