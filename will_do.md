
### type4_boost — "DCA + Inflection Boost + Partial Sell" (주식 수 증대 우선)

```yaml
type4_boost:
  description: "적립 + 변곡점 추가 매수 + 부분 매도 (주식 수 증대형)"
  interval_days: 90        # 적립 주기 (DCA)
  base_amount:             # 적립 1회 금액 (config 분리)
    KRW: 1000000           # 한국 100만원
    USD: 100               # 미국 $100
  inflection_boost: 1.0    # -→+ 변곡점 시 base_amount의 N배만큼 추가 매수
                           #   1.0 = 적립 1회분과 동일 금액 추가
                           #   0.5 = 적립 1회분의 절반만 추가
  sell_fraction: 0.30      # +→- 변곡점 시 보유분의 30%만 매도 (70% 코어 유지)
  price_guard: 1.10        # 직전 매도가 × 1.10 = 매수 허용 상한선
                           #   변곡점 발생일 종가가 이 상한선 이하면 추가 매수 실행
                           #   상한선 초과면 추가 매수 SKIP (= 매수 안 함)
                           #   예: last_sell = 100원 → 110원 이하에서만 매수
                           #   ※ 적립 매수(DCA)는 price_guard 적용 안 됨 (가격 무관)
```

**`price_guard` 동작 의미 명확화**:

| 조건 | 변곡점 추가 매수 |
|------|----------------|
| 변곡점일 종가 ≤ `last_sell × price_guard` | **매수 실행** (조건 만족) |
| 변곡점일 종가 > `last_sell × price_guard` | **매수 SKIP** (= 매수하지 않음) |
| `last_sell`이 아직 없음 (첫 사이클) | **매수 실행** (가격 가드 무효) |

- `price_guard = 1.00` → 매수 시점 가격이 직전 매도가 이하일 때만 매수 (가장 엄격, 사용자 원안)
- `price_guard = 1.10` → 직전 매도가의 110%까지는 매수 허용 (약간 완화)
- `price_guard = 1.20` → 직전 매도가의 120%까지 허용 (느슨함)
- `price_guard = ∞` (또는 비활성) → 가격 조건 없음 (Option B와 동일)

**파라미터 백테스트 권장**: `price_guard ∈ {1.00, 1.05, 1.10, 1.20}` 4가지로 그리드 서치.

### type3_im_boost — "DCA + Inflection Boost + Partial Sell" (주식 수 증대 우선)

```yaml
type3_im_boost:
  description: "적립 + 변곡점 추가 매수 + alpha (주식 수 증대형)"
  interval_days: 90        # 적립 주기 (DCA)
  base_amount:             # 적립 1회 금액 (config 분리)
    KRW: 1000000           # 한국 100만원
    USD: 100               # 미국 $100
  sell_fraction: 0      # +→- 변곡점 시 팔지 않는다. 그러나, 이 SELL 변곡점을 가격과 함께 기억을 해야 한다.
  inflection_boost: 1.0 + alpha    # -→+ 변곡점 시 base_amount의 N배만큼 추가 매수
                           # alpha는 바로 전 SELL 변곡점 가격 보다 더 싼 % 만큼을 더 추가로 산다. 예를 들어, alpha = 0.2 라면, 바로 전 SELL 변곡점 가격보다 20% 더 싼 가격에서 추가 매수한다는 의미이다.
                           #   1.0 = 적립 1회분과 동일 금액 추가
                           #   0.5 = 적립 1회분의 절반만 추가
  price_guard: 1.20        # 직전 매도가 × 1.10 = 매수 허용 상한선
                           #   변곡점 발생일 종가가 이 상한선 이하면 추가 매수 실행
                           #   상한선 초과면 추가 매수 SKIP (= 매수 안 함)
                           #   예: last_sell = 100원 → 110원 이하에서만 매수
                           #   ※ 적립 매수(DCA)는 price_guard 적용 안 됨 (가격 무관)
```

### type4_boost_opt — "DCA + Inflection Boost + Partial Sell" (주식 수 증대 우선)  + 변곡종 최적화 값 사용

```yaml
type4_boost_opt:
  description: "적립 + 변곡점 추가 매수 + 부분 매도 (주식 수 증대형) : 변곡점을 종목마다의 최적의 값을 적용 : type2_2_opt와 같은 방식으로 종목마다 다르게 변곡점 획득"
  interval_days: 90        # 적립 주기 (DCA)
  base_amount:             # 적립 1회 금액 (config 분리)
    KRW: 1000000           # 한국 100만원
    USD: 100               # 미국 $100
  inflection_boost: 1.0    # -→+ 변곡점 시 base_amount의 N배만큼 추가 매수
                           #   1.0 = 적립 1회분과 동일 금액 추가
                           #   0.5 = 적립 1회분의 절반만 추가
  sell_fraction: 0.30      # +→- 변곡점 시 보유분의 30%만 매도 (70% 코어 유지)
  price_guard: 1.10        # 직전 매도가 × 1.10 = 매수 허용 상한선
                           #   변곡점 발생일 종가가 이 상한선 이하면 추가 매수 실행
                           #   상한선 초과면 추가 매수 SKIP (= 매수 안 함)
                           #   예: last_sell = 100원 → 110원 이하에서만 매수
                           #   ※ 적립 매수(DCA)는 price_guard 적용 안 됨 (가격 무관)
```

**`price_guard` 동작 의미 명확화**:

| 조건 | 변곡점 추가 매수 |
|------|----------------|
| 변곡점일 종가 ≤ `last_sell × price_guard` | **매수 실행** (조건 만족) |
| 변곡점일 종가 > `last_sell × price_guard` | **매수 SKIP** (= 매수하지 않음) |
| `last_sell`이 아직 없음 (첫 사이클) | **매수 실행** (가격 가드 무효) |

- `price_guard = 1.00` → 매수 시점 가격이 직전 매도가 이하일 때만 매수 (가장 엄격, 사용자 원안)
- `price_guard = 1.10` → 직전 매도가의 110%까지는 매수 허용 (약간 완화)
- `price_guard = 1.20` → 직전 매도가의 120%까지 허용 (느슨함)
- `price_guard = ∞` (또는 비활성) → 가격 조건 없음 (Option B와 동일)

**파라미터 백테스트 권장**: `price_guard ∈ {1.00, 1.05, 1.10, 1.20}` 4가지로 그리드 서치.

### type3_im_boost_opt — "DCA + Inflection Boost + Partial Sell" (주식 수 증대 우선) + 변곡종 최적화 값 사용

```yaml
type3_im_boost_opt:
  description: "적립 + 변곡점 추가 매수 + alpha (주식 수 증대형)  : 변곡점을 종목마다의 최적의 값을 적용 : type2_2_opt와 같은 방식으로 종목마다 다르게 변곡점 획득"
  interval_days: 90        # 적립 주기 (DCA)
  base_amount:             # 적립 1회 금액 (config 분리)
    KRW: 1000000           # 한국 100만원
    USD: 100               # 미국 $100
  sell_fraction: 0      # +→- 변곡점 시 팔지 않는다. 그러나, 이 SELL 변곡점을 가격과 함께 기억을 해야 한다.
  inflection_boost: 1.0 + alpha    # -→+ 변곡점 시 base_amount의 N배만큼 추가 매수
                           # alpha는 바로 전 SELL 변곡점 가격 보다 더 싼 % 만큼을 더 추가로 산다. 예를 들어, alpha = 0.2 라면, 바로 전 SELL 변곡점 가격보다 20% 더 싼 가격에서 추가 매수한다는 의미이다.
                           #   1.0 = 적립 1회분과 동일 금액 추가
                           #   0.5 = 적립 1회분의 절반만 추가
  price_guard: 1.20        # 직전 매도가 × 1.10 = 매수 허용 상한선
                           #   변곡점 발생일 종가가 이 상한선 이하면 추가 매수 실행
                           #   상한선 초과면 추가 매수 SKIP (= 매수 안 함)
                           #   예: last_sell = 100원 → 110원 이하에서만 매수
                           #   ※ 적립 매수(DCA)는 price_guard 적용 안 됨 (가격 무관)
```


---

### type5_dd — "Inflection + Drawdown Sell" (코어 유지형)

```yaml
type5_dd:
  description: "전액 매수 + 의미 있는 drawdown에서만 부분 매도"
  drawdown_thresholds:
    first:  0.15           # 고점 대비 -15% → 50% 매도
    second: 0.25           # 고점 대비 -25% → 추가 30% 매도
  rebuy_price_guard: 1.1  # 매도가의 110% 이하에서만 재매수
```

**규칙**:
1. `-→+` 변곡점 시 전액 매수
2. **`+→-` 변곡점 무시** (whipsaw 방지)
3. 고점 대비 -15% drawdown 발생 시 50% 매도
4. 추가 -10% (-25% total) 발생 시 추가 30% 매도 (코어 20% 유지)
5. 재매수는 직전 매도가의 110% 이하에서만 (다시 싸지면)


### type2_2_opt_v - type2_2_opt의 변곡점 최적화 값을 이용하는데, 이때 plus_days와 minus_days를 판단할때 융통성을 두는 방법이다.

```yaml
type2_2_opt_v:
  description: >
    종목별 최적화 plus_days/minus_days로 type2_2 실행.
    optimize-streak --all-groups 결과(output/optimize/per_ticker/{group}/_summary.json)에서
    각 종목의 최적 파라미터를 로드하여 전액매수/전량매도 전략 수행.
    파라미터가 없는 종목은 type2_2b 기본값(plus=33, minus=5)으로 폴백.  +-variant_percent 범위 내에서 실제 매매 시점에 가장 가까운 날의 plus_days/minus_days 적용.
  variant_percent : 30  # 최적화된 plus_days/minus_days에 +-30% 융통성 허용  예를 들어 , 최적 plus_days가 30일인 경우, 21일(30 - 30%) ~ 39일(30 + 30%) 사이에서 plus_days가 결정될 수 있다. 최적 minus_days가 10일인 경우, 7일(10 - 30%) ~ 13일(10 + 30%) 사이에서 minus_days가 결정될 수 있다.  이 의미는 채 30일이 되지 않고 이평선과의 겹침이 발생한다고 하면 이때도 SELL , BUY하는 것이 가능하다는 의미이다.  최적화된 plus_days/minus_days에 +-30% 범위 내에서 실제 매매 시점에 가장 가까운 날의 plus_days/minus_days를 적용한다는 의미이다.  예를 들어, 최적화된 plus_days가 30일이고 variant_percent가 30%인 경우, 실제 매매 시점에서 21일에서 39일 사이의 plus_days 중에서 매매 시점에 가장 가까운 plus_days를 적용한다는 의미이다.
  fallback_plus_days: 1
  fallback_minus_days: 5
```