# MEV Simulator

A research-grade Python simulator of **Maximal Extractable Value (MEV)** in a
two-pool Ethereum-style decentralised exchange environment.

---

## What is MEV?

**Maximal Extractable Value** is profit extracted by a block producer or third-party
*searcher* by controlling the ordering, inclusion, or exclusion of transactions
within a block.  In a transparent public mempool, every pending transaction is
visible before it is confirmed — giving well-capitalised bots the ability to:

1. **Sandwich attack** a large pending swap (front-run + back-run around the victim)
2. **Arbitrage** price discrepancies between pools atomically
3. **Backrun** trades that will create a cross-pool spread, queuing a profitable
   arb to execute immediately after

Historical data from Flashbots (2020–2024) estimates cumulative Ethereum MEV
extraction exceeds **$1 billion USD**.

---

## The Three Attack Vectors

### 1. Sandwich Attack
```
Mempool: victim wants to buy USDC with 10 ETH
Bot sequence:
  [frontrun]  Bot buys USDC first   → ETH price falls (fewer USDC per ETH)
  [victim]    Victim gets worse rate → victim overpays
  [backrun]   Bot sells USDC back   → profit captured
```
Purely parasitic — extracts value from the victim without improving market state.

### 2. Cross-Pool Arbitrage
```
ETH/USDC pool:  ETH = $2 050  (price drifted up due to buy pressure)
ETH/DAI pool:   ETH = $1 980  (lagged)

Bot:  Spend $1 980 DAI → buy 1 ETH in DAI pool
      Sell  1 ETH      → receive $2 050 USDC in USDC pool
      Net profit:  $70 minus gas ≈ $58
```
Price-correcting — tightens the cross-pool spread, beneficial for long-run LP health.

### 3. Backrunning
```
Large victim swap: 50 ETH → USDC on ETH/USDC pool
  → ETH/USDC price drops; ETH/DAI price unchanged

Bot simulates victim's effect:
  → Plans cross-pool arb legs to execute immediately after the victim
  → Victim not harmed; bot captures the spread the victim created
```

---

## AMM Mechanics

Both pools implement the **Uniswap v2 constant-product invariant** `x · y = k`
with a **0.3% swap fee**:

```
amount_out = reserve_out × (amount_in × 0.997)
             ─────────────────────────────────────
             reserve_in + (amount_in × 0.997)
```

The fee grows `k` slightly with each trade, accruing to liquidity providers.

**Initial state:**
| Pool | ETH Reserves | Stablecoin Reserves | Initial Price |
|------|-------------|---------------------|---------------|
| ETH/USDC | 1 000 ETH | 2 000 000 USDC | $2 000/ETH |
| ETH/DAI  | 1 000 ETH | 2 000 000 DAI  | $2 000/ETH |

---

## Project Structure

```
mev-simulator/
├── simulate.py          ← Entry point (run this)
├── amm.py               ← Constant-product AMM (Uniswap v2)
├── mempool.py           ← Simulated public mempool
├── transactions.py      ← Transaction data model
├── naive_user.py        ← Random user transaction generator
├── block_builder.py     ← MEV-aware transaction ordering & execution
├── metrics.py           ← Per-block metrics collection
├── charts.py            ← Matplotlib chart generation
├── report.py            ← ReportLab PDF report
├── bots/
│   ├── base_bot.py      ← Abstract base class
│   ├── sandwich_bot.py  ← Sandwich attack strategy
│   ├── arbitrage_bot.py ← Cross-pool arbitrage strategy
│   └── backrun_bot.py   ← Reactive backrun strategy
└── output/              ← Generated charts + PDF report
```

---

## How to Run

```bash
python3 simulate.py
```

All dependencies are auto-installed if missing.  The full 1 000-block
simulation completes in **~6 seconds** on a modern laptop.

**Output files generated in `output/`:**
- `cumulative_mev.png`         — Cumulative profit per strategy
- `slippage_distribution.png`  — User slippage histogram
- `eth_usdc_price.png`         — Price path with sandwich markers
- `bot_competition_heatmap.png`— Per-block profit heatmap
- `mev_report.pdf`             — Full research-style PDF report

---

## Key Simulation Results (1 000 blocks · 30 055 user transactions)

| Metric | Value |
|--------|-------|
| **Total MEV extracted** | **$38 008 016** |
| User value lost (excess slippage) | $45 715 |
| Mean user price impact | 0.452% |
| 95th-percentile price impact | ~2.1% |

### Per-Strategy Performance

| Strategy | Total Profit | Active Blocks | Avg/Block | Capture Rate |
|----------|-------------|---------------|-----------|-------------|
| **SandwichBot** | **$20 150 806** | 487 / 1 000 | $41 377 | 35.0% |
| **ArbitrageBot** | **$11 951 654** | 479 / 1 000 | $24 951 | 100.0% |
| **BackrunBot** | **$5 905 556** | 492 / 1 000 | $12 003 | 52.7% |

### Key Findings

1. **Sandwich is the most profitable single strategy** — capturing ~53% of
   total MEV, but only activating on blocks with large user trades (≥ $4 000).

2. **Arbitrage is the most consistent** — 100% of detected opportunities were
   captured (it only proposes a trade when the math is verified profitable).
   ArbitrageBot and BackrunBot together correct cross-pool price divergences
   created by user activity.

3. **Naive users overpay by 0.45% on average** — with a long tail reaching
   ~10% for large trades that attract sandwich attacks.

4. **MEV scales with trade size** — the largest user trades attract all three
   bot types simultaneously, amplifying user slippage.

---

## Mitigation Strategies

| Mechanism | Protects Against |
|-----------|-----------------|
| **Private mempool** (Flashbots Protect) | Sandwiches, frontrunning |
| **Tight slippage limits** (< 0.5%) | Sandwich attacks |
| **TWAMM** (time-weighted order splitting) | Sandwich attacks |
| **MEV-Share / SUAVE** | Redirects MEV to users |
| **Batch auctions** (CoW Protocol) | All ordering-dependent MEV |

---

## References

1. P. Daian et al. "Flash Boys 2.0." IEEE S&P, 2020.
2. G. Angeris et al. "An Analysis of Uniswap Markets." 2021.
3. H. Adams et al. "Uniswap v2 Core." 2020.
4. D. Robinson, G. Konstantopoulos. "Ethereum is a Dark Forest." 2020.
5. Flashbots. "MEV-Explore v1." 2021.
