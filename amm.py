"""
Constant-Product Automated Market Maker (Uniswap v2 style).

Pool invariant:  x * y = k
Fee:             0.3% charged on amount_in (standard Uniswap v2)

The fee is deducted before the invariant calculation, meaning k grows
slightly with each trade.  This is intentional and matches Uniswap v2.

Token layout
------------
  token0 = ETH   (reserve_eth)
  token1 = USDC or DAI   (reserve_token)
  spot price  = reserve_token / reserve_eth   (e.g. 2 000 USDC per ETH)
"""
from __future__ import annotations
import copy
from typing import Tuple


class ConstantProductAMM:

    FEE = 0.003  # 0.3 % Uniswap v2 standard

    def __init__(
        self,
        name: str,
        reserve_eth: float,
        reserve_token: float,
        token_name: str,
    ) -> None:
        self.name = name
        self.reserve_eth = reserve_eth
        self.reserve_token = reserve_token
        self.token_name = token_name  # 'USDC' or 'DAI'

        # Telemetry
        self.price_history: list[tuple[int, float]] = []
        self.swap_count: int = 0
        self.volume_eth: float = 0.0
        self.volume_token: float = 0.0
        self.sandwich_blocks: list[int] = []  # blocks where a sandwich occurred

    # ------------------------------------------------------------------ #
    # Core AMM mechanics                                                   #
    # ------------------------------------------------------------------ #

    @property
    def k(self) -> float:
        return self.reserve_eth * self.reserve_token

    def get_price(self) -> float:
        """Spot price: token units per 1 ETH."""
        return self.reserve_token / self.reserve_eth

    def get_amount_out(self, amount_in: float, token_in: str) -> float:
        """
        Compute output for a given input using the CPAMM formula.

            amount_out = reserve_out * (amount_in * (1-fee))
                         / (reserve_in + amount_in * (1-fee))

        Parameters
        ----------
        amount_in : float
            Raw amount to swap (fee not yet deducted).
        token_in : str
            'ETH' or the pool's token (USDC/DAI).

        Returns
        -------
        float
            Output token amount (always positive).
        """
        if amount_in <= 0:
            return 0.0

        amount_in_fee = amount_in * (1.0 - self.FEE)

        if token_in == "ETH":
            reserve_in  = self.reserve_eth
            reserve_out = self.reserve_token
        else:
            reserve_in  = self.reserve_token
            reserve_out = self.reserve_eth

        return (reserve_out * amount_in_fee) / (reserve_in + amount_in_fee)

    def get_price_impact(self, amount_in: float, token_in: str) -> float:
        """
        Fractional price impact (slippage) for a hypothetical trade.

        Returns the fraction by which the execution price is worse than
        the pre-trade spot price.  Always >= 0.
        """
        if amount_in <= 0:
            return 0.0

        spot = self.get_price()           # token per ETH
        amount_out = self.get_amount_out(amount_in, token_in)

        if amount_out <= 0:
            return 1.0

        if token_in == "ETH":
            # Selling ETH, receiving token.
            # Effective price received: token_out / eth_in  (should be <= spot)
            exec_price = amount_out / amount_in
            return max(0.0, (spot - exec_price) / spot)
        else:
            # Selling token, receiving ETH.
            # Cost per ETH: token_in / eth_out  (should be >= spot)
            exec_price = amount_in / amount_out
            return max(0.0, (exec_price - spot) / spot)

    def get_optimal_arb_amount(self, other: "ConstantProductAMM") -> float:
        """
        Compute the input amount (ETH) that equalises prices between two
        pools.  Derived analytically from the CPAMM invariant.

        Returns the ETH amount to sell into the *expensive* pool (higher
        token/ETH ratio) to move both pools to the same price.

        If both pools already have the same price (or the price difference
        is negligibly small) returns 0.
        """
        # Let pool A be the one where ETH is *cheaper* (lower price = fewer
        # token per ETH). We want to buy ETH on A (spend token) and sell ETH
        # on B (receive token).
        # Equivalently, we find how much token to spend on A to equalise.
        # Using the closed-form solution from the Uniswap arbitrage literature:
        #
        #   optimal_eth_in = sqrt(x_a * x_b * y_a / y_b) - x_a   (simplified)
        #
        # where A is the pool with more tokens per ETH (higher price).
        # Here we compute the ETH to send into the cheaper pool.

        p_self  = self.get_price()   # token per ETH
        p_other = other.get_price()

        if abs(p_self - p_other) / max(p_self, p_other) < 1e-6:
            return 0.0

        # Identify cheaper / expensive pool (ETH price in tokens)
        if p_self > p_other:
            cheap, expensive = other, self
        else:
            cheap, expensive = self, other

        # ETH in cheap pool is *expensive* if price is low (fewer tokens per
        # ETH means ETH is undervalued in token terms? no — high price means
        # ETH is expensive). Let's be explicit:
        #
        # cheap pool  : p_cheap < p_exp  — ETH is *cheaper* here in token terms
        #               → buy ETH here (spend token, receive ETH)
        # expensive pool: p_exp > p_cheap — ETH is *expensive*
        #               → sell ETH here (spend ETH, receive token)
        #
        # Optimal ETH to sell into expensive pool (closed-form, no fees):
        #   delta = sqrt( x_exp * y_cheap / (y_exp / x_cheap) ) ...
        #
        # For simplicity we use the well-known formula:
        #   delta_eth = ( sqrt(x_e * x_c * p_e) - x_e ) / (1 + fee)
        # This is an approximation; exact solution requires quadratic.

        x_e = expensive.reserve_eth
        y_e = expensive.reserve_token  # noqa: F841
        x_c = cheap.reserve_eth        # noqa: F841
        y_c = cheap.reserve_token

        # Cross-pool price ratio
        ratio = y_c / x_c / (y_e / x_e)  # > 1 since cheap.price < exp.price

        if ratio <= 1.0:
            return 0.0

        # Amount of ETH to sell into expensive pool (received from cheap pool)
        import math
        delta = x_e * (math.sqrt(ratio) - 1.0) / (1.0 + self.FEE)
        return max(0.0, delta)

    def swap(
        self,
        amount_in: float,
        token_in: str,
        min_amount_out: float = 0.0,
    ) -> Tuple[float, float]:
        """
        Execute a swap and mutate reserves.

        Parameters
        ----------
        amount_in : float
        token_in  : str   ('ETH' or pool token symbol)
        min_amount_out : float   Revert threshold (0 = unlimited slippage).

        Returns
        -------
        (amount_out, price_impact) : Tuple[float, float]

        Raises
        ------
        ValueError
            If output < min_amount_out (slippage protection triggered).
        """
        price_impact = self.get_price_impact(amount_in, token_in)
        amount_out   = self.get_amount_out(amount_in, token_in)

        if amount_out < min_amount_out:
            raise ValueError(
                f"Slippage: received {amount_out:.6f} < min {min_amount_out:.6f}"
            )

        if token_in == "ETH":
            self.reserve_eth   += amount_in
            self.reserve_token -= amount_out
            self.volume_eth    += amount_in
            self.volume_token  += amount_out
        else:
            self.reserve_token += amount_in
            self.reserve_eth   -= amount_out
            self.volume_eth    += amount_out
            self.volume_token  += amount_in

        self.swap_count += 1
        return amount_out, price_impact

    # ------------------------------------------------------------------ #
    # Utility                                                              #
    # ------------------------------------------------------------------ #

    def record_price(self, block_number: int) -> None:
        self.price_history.append((block_number, self.get_price()))

    def copy(self) -> "ConstantProductAMM":
        """Shallow copy for simulation / what-if analysis."""
        c = ConstantProductAMM(
            self.name, self.reserve_eth, self.reserve_token, self.token_name
        )
        c.price_history = self.price_history.copy()
        c.swap_count    = self.swap_count
        c.volume_eth    = self.volume_eth
        c.volume_token  = self.volume_token
        return c

    def __repr__(self) -> str:
        return (
            f"AMM({self.name}  ETH={self.reserve_eth:,.2f}  "
            f"{self.token_name}={self.reserve_token:,.2f}  "
            f"price={self.get_price():.4f})"
        )
