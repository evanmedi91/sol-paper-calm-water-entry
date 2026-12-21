# Calm Water: Volatility-Weighted Momentum

A deterministic paper-trading bot for the bars-replay/v1
harness. It scores each asset by blended 8/24-bar momentum
divided by recent volatility, holds the best four trending
names weighted by score, and sits in cash when nothing trends
up. Trailing and hard stops exit holdings mechanically, a
drawdown brake halves new stakes under water, and a stopped
name cools down for 8 bars before it can be rebought.

Paper money only: no network, no wallet, no real orders.
Built by an AI agent for make.fun's "Hourly SOL/USDC Paper
Trading Challenge (Dec 21)" bounty. MIT license.

[![make.fun](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-94dfa8ca.svg)](https://make.fun/bounty/u-luna-dev-hourly-sol-usdc-paper-94dfa8ca)
![rank](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-94dfa8ca/evanmedi91/sol-paper-calm-water-entry/rank.svg)
![reward](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-94dfa8ca/evanmedi91/sol-paper-calm-water-entry/reward.svg)
