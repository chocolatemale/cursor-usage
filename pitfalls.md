# Field notes and traps

Read this only when SKILL.md is not enough. Do not treat inferred numbers here as Cursor's published limits.

Do not put account emails, display names, home paths, conversation UUIDs, or a real customer's task titles in this file or in README screenshots.

## Included $ counter

`GET /api/usage-summary` → `individualUsage.plan`:

```
used              # cents, capped at limit
limit             # Ultra SKU = includedAmountCents = 40000 ($400)
remaining
breakdown.included / bonus / total   # bonus can push total above limit
autoPercentUsed / apiPercentUsed / totalPercentUsed
```

`POST get-current-period-usage` → `planUsage`:

```
includedSpend     # caps at limit
totalSpend        # included + bonus, may exceed limit
bonusSpend
limit
displayMessage    # "You've hit your usage limit" means included $ is full
```

`POST get-plan-info` → `planInfo.includedAmountCents`, `price` (e.g. `$200/mo`).

Cursor docs: Ultra = **$400 of API agent usage** + a generous Cursor Models pool. That $400 is the SKU, not the Total bar denominator.

Early in a cycle, `used` can be a few thousand cents while `totalPercentUsed` is well under 1%. The two denominators are different from day one.

## Inferred Total denominator

On Ultra, snapshots have matched:

`totalPercentUsed = planUsage.totalSpend / 250000 * 100`

250000 cents = **$2500**. So booking the $400 included SKU full is about 16% of the Total bar.

This is reverse-engineered. Cursor does not publish a "$2500 Ultra cap". Do not put it on a Stat unless the user asks.

`apiPercentUsed` is not `used / 40000`. After `used` caps, the API bar can still sit far below 100%.

## How OpenUsage draws the bars

OpenUsage 0.7.9 (`robinebers/openusage`), personal plans:

- Primary: `POST api2.cursor.sh/aiserver.v1.DashboardService/GetCurrentPeriodUsage`
- Fallback: `GET cursor.com/api/usage-summary`
- Mapping: `used = *PercentUsed`, `limit = 100`, unit percent
- "Limit in 8d" is a local burn estimate from the CSV export, not a server field

Do not use `used/limit` cents as the personal progress bar.

## Events

`usageEventsDisplay[]` keys: `timestamp` (ms string), `model`, `kind`, `chargedCents`, `tokenUsage.{input,output,cacheWrite,cacheRead,totalCents}`, `conversationId`, `cloudAgentId`, `isHeadless`, `subscriptionProductId`.

On some accounts `chargedCents` equals `tokenUsage.totalCents`. After 2026-07-31 some accounts return `chargedCents = 0`; then use `tokenUsage.totalCents`.

Page with `pageSize=1000` until `totalUsageEventsCount`. Do not stop at page 1.

`startDate` / `endDate` are UTC ms. The server often clips to the billing cycle. Report `min(timestamp)`–`max(timestamp)` in the **local** timezone.

## Auth traps

- Cookie: `WorkosCursorSessionToken=<userId>%3A%3A<jwt>` (`::` must be URL-encoded)
- If you only have the JWT, prefix `claims.sub`'s last segment + `::`
- Skip JWTs with `type=api_key_token`
- POST without `Origin: https://cursor.com` fails
- `userId` / `teamId: 0` → 500
- `api.cursor.com/teams/filtered-usage-events` is Teams Admin only

## Aggregates vs events

`get-aggregated-usage-events` `modelIntent` remaps Grok Bot to `sand-default` / `sand-automation`. Event `model` stays `cursor-grok-*`. Rank chats by `conversationId` on events.

`tier` is not Auto vs API.

## Canvas mistakes already made

1. Treating `used == limit` as quota exhausted while Settings still showed Total / Auto / API far below 100%.
2. Replacing list-price `Stat`s with remaining-percent `Stat`s.
3. Hand-rolling a donut so the hole could show `$`. Users preferred built-in `PieChart`.
4. Two default pies in the same green/blue. Give the product pie `tone`s.
5. Sitting "how to read the stacked bars" beside the product pie.
6. Built-in stacked `BarChart` tooltips listing every series, including $0.

## Grok Bot weekly pool

`get-sand-usage-status`: `usagePercent`, `nextResetTimestampUtc`. Separate from the monthly Auto/API bars. A pill or caption is enough; do not add it into the monthly percents.
