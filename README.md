# xbox-fort-redeem

**Redeem purchased Xbox Fortnite rewards through Epic's API — without an Xbox
console, without the Xbox app, and without launching Fortnite.** You approve a
Microsoft device code once; the tool performs the Xbox Live exchange and the
redemption call for you.

![Python](https://img.shields.io/badge/python-3.9%2B-blue)
![License](https://img.shields.io/badge/license-MIT-green)

> **Verified 2026-12-03.** A real Xbox purchase was redeemed end to end and the
> cosmetics appeared in `QueryProfile` immediately. See
> [docs/CONFIRMED.md](docs/CONFIRMED.md).

## Why

Fortnite normally claims store purchases when the game starts. If you bought a
pack but cannot or do not want to launch the game or an Xbox console, this tool
calls the same redemption operation directly:

```
POST /fortnite/api/game/v2/profile/{accountId}/client/RedeemRealMoneyPurchases
```

It is for **your own account and your own purchases**. It does not bypass
purchase verification, does not invent receipts, and is not affiliated with
Epic or Microsoft. Private APIs can change or be restricted at any time; use at
your own risk.

## How it works

1. **Microsoft device code** — you open `microsoft.com/link`, enter a code, and
   approve. No password is typed into the tool.
2. **Xbox Live** — the Microsoft token becomes an Xbox user token, then an XSTS
   token issued for Epic's relying party.
3. **Epic link** — `external_auth` with `external_auth_type=xbl_xtoken` against
   an Xbox Epic client (`fortniteXboxGameClient` or `fortniteXSXGameClient`).
4. **Redeem** — one call with:

   ```json
   {
     "appStore": "MicrosoftStore",
     "authTokens": ["XBL3.0 x=<uhs>;<xsts-token>"],
     "receiptIds": [],
     "refreshType": "ForceAll",
     "verifierModeOverride": "DefaultToConfig",
     "purchaseCorrelationId": ""
   }
   ```

```
Microsoft account ──device code──> Xbox user token ──> XSTS
                                                     │
                              Epic external_auth/xbl_xtoken
                                                     │
                                        Epic access token
                                                     │
                             RedeemRealMoneyPurchases (MicrosoftStore)
                                                     │
                                          cosmetics in QueryProfile
```

## Requirements

- Python 3.9+ (standard library only).
- A Microsoft account that owns the purchase and has an Xbox profile.
- The Epic account already linked to that Microsoft/Xbox account.

You do **not** need an Xbox console, the Xbox app, Xbox Cloud Gaming, or a
Fortnite install.

## Install

```bash
git clone https://github.com/vynxc/xbox-fort-redeem.git
cd xbox-fort-redeem
python3 -m xredeem --help
```

Optionally install the `xredeem` command:

```bash
pip install -e .
xredeem --help
```

## Usage

Link the account:

```bash
python3 -m xredeem login --mode xbox
```

Open the printed URL, enter the code, approve. The session is written to
`~/.config/xbox-fort-redeem/session.json` with mode `0600`.

Check it, and look at what the account owns:

```bash
python3 -m xredeem status
python3 -m xredeem profiles --profile athena --limit 10
python3 -m xredeem profiles --profile common_core --limit 5
```

Dry run first — this sends nothing:

```bash
python3 -m xredeem redeem --dry-run --yes
```

Then redeem:

```bash
python3 -m xredeem redeem \
  --refresh-type ForceAll \
  --check-profile athena \
  --save-response responses/redeem.json
```

Limit it to a specific receipt of your own:

```bash
python3 -m xredeem redeem --receipt-id YOUR_RECEIPT_ID
```

If the Epic exchange is rejected after the Microsoft step, the Xbox credentials
are already saved. Retry without another sign-in:

```bash
python3 -m xredeem login --mode xbox --resume
```

## Verified result

One `ForceAll` request with `MicrosoftStore` returned HTTP 200 and granted:

| Bundle | Contents |
| --- | --- |
| `GiftBox:gb_rmtoffer` | 800 V-Bucks, Jade outfit, back bling, pickaxe, and wrap |
| `GiftBox:gb_subscription_purchased` | Golden Valley outfit, back bling, pickaxe, and 3 Frozen Touch styles |

`common_core` gained 3 items and the response contained a `CatalogPurchase`
notification. The full experiment log is in
[docs/CONFIRMED.md](docs/CONFIRMED.md).

## Why `MicrosoftStore`?

`XboxLiveStore` (enum value 7) exists in the game's SDK, but the live backend
has no real-money accessor for it:

```
400 invalid_parameter: AppStore XBOX_LIVE doesn't have a valid RMT accessor
```

`MicrosoftStore` is the value that works for Xbox purchases. The auth token
must be the XSTS header form, not an Epic access token and not a
`platformToken` result. The `platformToken` route needs a Microsoft
authorization code that Epic's web page consumes on redirect; the confirmed
flow never calls it.

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| `AADSTS700016` on `/consumers` | Expected; the tool falls back to Live Connect v1 automatically |
| Xbox `400` on `user.authenticate` | Ensure `AuthMethod: RPS` is sent (already handled) |
| Epic `client_disabled` | The old iOS client is dead; the tool uses the Xbox clients |
| `invalid_external_auth_token` | Use `XBL3.0 x=<uhs>;<token>` and the Epic relying party |
| `AppStore XBOX_LIVE doesn't have a valid RMT accessor` | Use `--store MicrosoftStore` |
| `500 server_error` on MicrosoftStore | Token shape is wrong; use the XSTS header |
| XSTS `2148916233` | The Microsoft account has no Xbox profile |
| XSTS `2148916238` | Child account; needs a Microsoft family group |

## Security and secrets

- The session file is written atomically with mode `0600` and is **gitignored**.
- The repository contains no tokens, account IDs, gamertags, or device auths.
  The test suite uses fake values only.
- `scripts/check_secrets.sh` and CI reject tracked session/device-auth files and
  token-like strings (`eg1~`, Microsoft codes, long `XBL3.0` values).
- Tokens are masked in normal output. `token --show` is the only way to print
  one.
- Remove the session when done: `python3 -m xredeem logout`.

## Development

```bash
python3 -m unittest discover -v
./scripts/check_secrets.sh
```

49 tests cover the request shape, safety rails, token exchanges, XSTS error
mapping, HTTP retries, session permissions, exchange-code parsing, and the CLI
dry-run path. No network is used by the tests.

```
xredeem/
  cli.py      commands and output
  auth.py     Microsoft / Xbox / Epic token chains
  api.py      QueryProfile + RedeemRealMoneyPurchases
  http.py     urllib transport with retries
  store.py    atomic 0600 session storage
tests/        unittest suite with a fake transport
docs/         confirmed experiment log
```

## Credits

- [FortniteEndpointsDocumentation](https://github.com/LeleDerGrasshalmi/FortniteEndpointsDocumentation)
- [EpicClients](https://github.com/Jaren8r/EpicClients) for enabled client IDs
- [Xbox XSTS login flow](https://gist.github.com/Jaren8r/49bc807e0a0f269b91f6d31f3381a0ea)
  for the `XBL3.0 x=<uhs>;<token>` format

## License

MIT — see [LICENSE](LICENSE).
