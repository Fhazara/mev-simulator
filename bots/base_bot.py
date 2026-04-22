"""
Abstract base class for all MEV bots.
"""
from __future__ import annotations
from abc import ABC, abstractmethod
from typing import Dict, List, TYPE_CHECKING

if TYPE_CHECKING:
    from amm import ConstantProductAMM
    from transactions import Transaction


class BaseBot(ABC):
    GAS_PER_SWAP   = 150_000
    GAS_PRICE_GWEI = 100.0
    ETH_PRICE_USD  = 2_000.0

    def __init__(self, name, eth_balance=100.0, usdc_balance=500_000.0,
                 dai_balance=500_000.0, min_profit_eth=0.005):
        self.name = name
        self.min_profit_eth = min_profit_eth
        self.eth_balance  = eth_balance
        self.usdc_balance = usdc_balance
        self.dai_balance  = dai_balance
        self._initial_eth  = eth_balance
        self._initial_usdc = usdc_balance
        self._initial_dai  = dai_balance
        self.opportunities_detected  = 0
        self.opportunities_captured  = 0
        self.total_gas_spent_eth     = 0.0
        self.total_profit_eth        = 0.0
        self.profit_per_block: List[float] = []
        self.wins_per_block:   List[float] = []

    @abstractmethod
    def analyze_mempool(self, pending_txs, pools, block_number):
        pass

    def balance(self, token):
        return {"ETH": self.eth_balance, "USDC": self.usdc_balance,
                "DAI": self.dai_balance}[token]

    def debit(self, token, amount):
        if token == "ETH":   self.eth_balance  -= amount
        elif token == "USDC": self.usdc_balance -= amount
        elif token == "DAI":  self.dai_balance  -= amount

    def credit(self, token, amount):
        if token == "ETH":   self.eth_balance  += amount
        elif token == "USDC": self.usdc_balance += amount
        elif token == "DAI":  self.dai_balance  += amount

    def gas_cost_eth(self, n_txs=1):
        return n_txs * self.GAS_PER_SWAP * self.GAS_PRICE_GWEI * 1e-9

    def make_tx(self, tx_type, amount_in, token_in, token_out, pool_name,
                target_tx_id=None, second_pool=None, gas_price=None):
        from transactions import Transaction
        return Transaction(
            tx_type=tx_type, sender=self.name,
            amount_in=amount_in, token_in=token_in,
            token_out=token_out, pool_name=pool_name,
            gas_price=gas_price if gas_price is not None else self.GAS_PRICE_GWEI,
            gas_limit=self.GAS_PER_SWAP, min_amount_out=0.0,
            target_tx_id=target_tx_id, second_pool=second_pool,
        )

    def portfolio_value_usd(self, eth_price=None):
        ep = eth_price or self.ETH_PRICE_USD
        return self.eth_balance * ep + self.usdc_balance + self.dai_balance

    def initial_portfolio_value_usd(self, eth_price=None):
        ep = eth_price or self.ETH_PRICE_USD
        return self._initial_eth * ep + self._initial_usdc + self._initial_dai

    def pnl_usd(self, eth_price=None):
        return self.portfolio_value_usd(eth_price) - self.initial_portfolio_value_usd(eth_price)

    @property
    def capture_rate(self):
        if self.opportunities_detected == 0:
            return 0.0
        return self.opportunities_captured / self.opportunities_detected

    def __repr__(self):
        return (f"{self.name}(det={self.opportunities_detected}, "
                f"cap={self.opportunities_captured}, "
                f"profit={self.total_profit_eth:.4f} ETH)")
