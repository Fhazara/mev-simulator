"""
Block Builder / Sequencer.

Responsible for:
  1. Collecting all pending user transactions + bot-injected transactions.
  2. Ordering them to maximise extractable value (gas-price priority
     with MEV-aware placement for sandwiches and backruns).
  3. Executing the ordered list against the live pool states.
  4. Returning per-block execution results for metrics collection.

Ordering rules
--------------
  • sandwich_front  → placed immediately before its target_tx_id
  • sandwich_back   → placed immediately after  its target_tx_id
  • backrun (leg1)  → placed immediately after  its target_tx_id (a user tx)
  • backrun (leg2)  → placed immediately after  its target_tx_id (= leg1)
  • arbitrage       → inserted at head of block (highest gas, no target)
  • user_swap       → ordered by gas_price descending among peers

This mirrors Ethereum's pre-Flashbots MEV landscape where searchers
could bribe miners via gas tips to achieve specific ordering.
"""
from __future__ import annotations
from typing import Dict, List, Tuple, Any
from collections import defaultdict

from transactions import Transaction
from amm import ConstantProductAMM


# ---------------------------------------------------------------------------
# Execution result record
# ---------------------------------------------------------------------------

class BlockResult:
    def __init__(self, block_number: int):
        self.block_number   = block_number
        self.executed_txs:  List[Transaction] = []
        self.reverted_txs:  List[Transaction] = []
        self.mev_extracted_eth: float = 0.0    # sum across all bot profits
        self.user_value_lost_eth: float = 0.0  # extra slippage vs no-MEV baseline
        self.sandwich_blocks: List[int] = []   # pools that were sandwiched
        self.bot_profits: Dict[str, float] = defaultdict(float)
        self.user_slippages: List[float] = []  # per-user-tx price impact
        self.price_usdc_start: float = 0.0
        self.price_usdc_end:   float = 0.0
        self.price_dai_start:  float = 0.0
        self.price_dai_end:    float = 0.0


# ---------------------------------------------------------------------------
# Block Builder
# ---------------------------------------------------------------------------

class BlockBuilder:

    ETH_PRICE_USD = 2_000.0

    def build_and_execute(
        self,
        user_txs:    List[Transaction],
        bot_txs:     List[Transaction],
        pools:       Dict[str, ConstantProductAMM],
        bots:        list,   # List[BaseBot]
        block_number: int,
    ) -> BlockResult:
        """
        Main entry point.  Mutates pool reserves in-place.
        Updates each bot's balance after its transactions execute.
        Returns a BlockResult with full execution telemetry.
        """
        result = BlockResult(block_number)
        pool_usdc = pools["ETH/USDC"]
        pool_dai  = pools["ETH/DAI"]

        result.price_usdc_start = pool_usdc.get_price()
        result.price_dai_start  = pool_dai.get_price()

        # ---- Order transactions ----------------------------------------
        ordered = self._order_transactions(user_txs, bot_txs)

        # ---- Snapshot: ideal user outputs (no MEV baseline) ------------
        # We calculate what each user would have received WITHOUT any bot txs
        # to quantify the MEV-induced slippage cost.
        ideal_outputs = self._compute_ideal_outputs(user_txs, pools)

        # ---- Execute ----------------------------------------------------
        # Track bot running output so linked (leg2) transactions know how
        # much ETH was actually produced by leg1.
        tx_outputs: Dict[str, float] = {}   # tx_id -> amount_out

        bot_lookup = {b.name: b for b in bots}

        for tx in ordered:
            pool = pools.get(tx.pool_name)
            if pool is None:
                tx.reverted    = True
                tx.revert_reason = f"Unknown pool: {tx.pool_name}"
                result.reverted_txs.append(tx)
                continue

            # For arbitrage / backrun leg2: use actual output of leg1
            amount_in = tx.amount_in
            if tx.target_tx_id and tx.target_tx_id in tx_outputs:
                # Second leg of arb or backrun: input = actual output of leg1
                if tx.tx_type in ("arbitrage", "backrun"):
                    amount_in = tx_outputs[tx.target_tx_id]

            try:
                amount_out, price_impact = pool.swap(
                    amount_in,
                    tx.token_in,
                    min_amount_out=tx.min_amount_out,
                )
            except ValueError as e:
                tx.reverted      = True
                tx.revert_reason = str(e)
                result.reverted_txs.append(tx)
                continue

            tx.amount_out   = amount_out
            tx.price_impact = price_impact
            tx.executed     = True
            tx.block_number = block_number
            tx_outputs[tx.tx_id] = amount_out

            # Track gas cost
            gas_eth = tx.gas_cost_eth

            # ---- Update bot balances ------------------------------------
            bot = bot_lookup.get(tx.sender)
            if bot is not None:
                bot.debit(tx.token_in,  amount_in)
                bot.credit(tx.token_out, amount_out)
                bot.total_gas_spent_eth += gas_eth
                bot.debit("ETH", gas_eth)

            # ---- User slippage tracking ---------------------------------
            if tx.tx_type == "user_swap":
                ideal_out = ideal_outputs.get(tx.tx_id, 0.0)
                if ideal_out > 0:
                    slip = (ideal_out - amount_out) / ideal_out
                    slip = max(0.0, slip)
                    tx.slippage_vs_expected = slip
                    result.user_slippages.append(slip)
                    # Convert value lost to ETH
                    if tx.token_out == "ETH":
                        lost_eth = max(0.0, ideal_out - amount_out)
                    else:
                        lost_eth = max(0.0, ideal_out - amount_out) / pool.get_price()
                    result.user_value_lost_eth += lost_eth
                result.user_slippages.append(price_impact)

            result.executed_txs.append(tx)

        # ---- Compute per-bot profits for this block --------------------
        for bot in bots:
            # Profit this block = portfolio change since last block
            # We approximate by tracking the block's bot txs
            block_profit_eth = 0.0
            gas_spent_eth    = 0.0
            n_opportunities  = 0

            for tx in result.executed_txs:
                if tx.sender != bot.name:
                    continue
                # Count sandwich and arb starts as captured opportunities
                if tx.tx_type in ("sandwich_front", "arbitrage", "backrun"):
                    if hasattr(tx, "_expected_profit_eth"):
                        n_opportunities += 1

            # Approximate profit from balance delta
            # (We recompute from final balances, not per-tx tracking,
            #  because the full sandwich circle completes across multiple txs.)
            # For block-level metrics we use the total portfolio value change.
            # (We record it as 0 here; the top-level simulate.py handles it
            #  by comparing portfolio before/after the block.)

            result.bot_profits[bot.name] = 0.0   # filled in by simulate.py

        result.price_usdc_end = pool_usdc.get_price()
        result.price_dai_end  = pool_dai.get_price()

        # Mark sandwich blocks on pool objects
        for tx in result.executed_txs:
            if tx.tx_type == "sandwich_front":
                pools[tx.pool_name].sandwich_blocks.append(block_number)
                break

        return result

    # ------------------------------------------------------------------ #
    # Transaction ordering                                                  #
    # ------------------------------------------------------------------ #

    def _order_transactions(
        self,
        user_txs: List[Transaction],
        bot_txs:  List[Transaction],
    ) -> List[Transaction]:
        """
        Return a single ordered list respecting MEV placement rules.

        Priority:
          1. arbitrage bots (highest gas, no victim dependency)
          2. Interleaved user + sandwich bots (ordered by gas within each group)
          3. Backrun bots (after their victim)
        """
        # ---- Categorise bot transactions --------------------------------
        sandwich_fronts: Dict[str, Transaction] = {}   # target_tx_id -> tx
        sandwich_backs:  Dict[str, Transaction] = {}
        backrun_leg1:    Dict[str, Transaction] = {}   # target_tx_id (user) -> tx
        backrun_leg2:    Dict[str, List[Transaction]] = defaultdict(list)  # after leg1
        arb_txs:         List[Transaction] = []

        for tx in bot_txs:
            if tx.tx_type == "sandwich_front":
                # Keep highest-gas frontrun if multiple bots target same victim
                existing = sandwich_fronts.get(tx.target_tx_id)
                if existing is None or tx.gas_price > existing.gas_price:
                    sandwich_fronts[tx.target_tx_id] = tx
            elif tx.tx_type == "sandwich_back":
                existing = sandwich_backs.get(tx.target_tx_id)
                if existing is None or tx.gas_price > existing.gas_price:
                    sandwich_backs[tx.target_tx_id] = tx
            elif tx.tx_type == "backrun":
                # leg1: target is a user tx_id; leg2: target is leg1 tx_id
                # We distinguish by whether target_tx_id matches a user tx
                user_ids = {t.tx_id for t in user_txs}
                if tx.target_tx_id in user_ids:
                    existing = backrun_leg1.get(tx.target_tx_id)
                    if existing is None or tx.gas_price > existing.gas_price:
                        backrun_leg1[tx.target_tx_id] = tx
                else:
                    backrun_leg2[tx.target_tx_id].append(tx)
            elif tx.tx_type == "arbitrage":
                arb_txs.append(tx)

        # ---- Sort user txs by gas price (descending) --------------------
        sorted_user = sorted(user_txs, key=lambda t: -t.gas_price)

        # ---- Build ordered list -----------------------------------------
        ordered: List[Transaction] = []

        # Arbitrage goes first (highest gas priority, independent)
        ordered.extend(sorted(arb_txs, key=lambda t: -t.gas_price))

        # Now weave in sandwich pairs and backruns around user txs
        for tx in sorted_user:
            # Frontrun inserted just before the victim
            front = sandwich_fronts.get(tx.tx_id)
            if front is not None:
                ordered.append(front)

            ordered.append(tx)

            # Backrun leg1 inserted just after the victim
            back_leg1 = backrun_leg1.get(tx.tx_id)
            if back_leg1 is not None:
                ordered.append(back_leg1)
                # leg2 follows immediately after leg1
                for leg2 in backrun_leg2.get(back_leg1.tx_id, []):
                    ordered.append(leg2)

            # Sandwich backrun inserted just after the victim
            back = sandwich_backs.get(tx.tx_id)
            if back is not None:
                ordered.append(back)

        return ordered

    # ------------------------------------------------------------------ #
    # Ideal output baseline (no-MEV counterfactual)                       #
    # ------------------------------------------------------------------ #

    def _compute_ideal_outputs(
        self,
        user_txs: List[Transaction],
        pools:    Dict[str, ConstantProductAMM],
    ) -> Dict[str, float]:
        """
        Compute what each user would receive if they executed alone
        at the current pool state, in user-tx arrival order, with no
        bot transactions interfering.

        This is our MEV-free baseline for slippage comparison.
        """
        ideal: Dict[str, float] = {}
        pool_copies = {name: p.copy() for name, p in pools.items()}

        for tx in sorted(user_txs, key=lambda t: -t.gas_price):
            pool = pool_copies.get(tx.pool_name)
            if pool is None:
                continue
            try:
                out, _ = pool.swap(tx.amount_in, tx.token_in)
                ideal[tx.tx_id] = out
            except (ValueError, ZeroDivisionError):
                ideal[tx.tx_id] = 0.0

        return ideal
