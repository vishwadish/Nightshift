```
11 tokens, ~166 h of 1-min candles each · train = first 60%, test = last 40%
net % per trade after costs · 'total' = sum of trade % (a $50 position each)

DIP: 80 settings with 20+ training trades; the 3 best on training, then their test
  {'n': 60, 'x': 2.5, 'tp': 1.5, 'sl': 1.0, 'hold': 120}
      train +0.189%/trade n=21 win 62% | test +0.340%/trade n=3 win 67% total +1.0%
  {'n': 60, 'x': 2.5, 'tp': 3.0, 'sl': 1.0, 'hold': 120}
      train +0.175%/trade n=20 win 55% | test +0.747%/trade n=3 win 67% total +2.2%
  {'n': 60, 'x': 2.5, 'tp': 1.5, 'sl': 1.0, 'hold': 30}
      train +0.132%/trade n=21 win 62% | test +0.340%/trade n=3 win 67% total +1.0%
  positive on both: 13 of 80 settings

BREAKOUT: 72 settings with 20+ training trades; the 3 best on training, then their test
  {'n': 30, 'k': 2.0, 'tp': 3.0, 'sl': 4.0, 'hold': 30}
      train -0.435%/trade n=650 win 22% | test -0.409%/trade n=440 win 22% total -179.8%
  {'n': 30, 'k': 4.0, 'tp': 0.75, 'sl': 4.0, 'hold': 30}
      train -0.435%/trade n=606 win 27% | test -0.394%/trade n=427 win 30% total -168.1%
  {'n': 30, 'k': 2.0, 'tp': 3.0, 'sl': 2.0, 'hold': 30}
      train -0.435%/trade n=650 win 22% | test -0.410%/trade n=440 win 22% total -180.6%
  positive on both: 0 of 72 settings

BOUNCE: 0 settings with 20+ training trades; the 3 best on training, then their test
  positive on both: 0 of 0 settings

```
