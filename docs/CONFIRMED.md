# Confirmed end-to-end redemption — 2026-12-03

This is the experiment log for the first confirmed run. No account IDs,
gamertags, or tokens are included.

## Result

A single `RedeemRealMoneyPurchases` call returned HTTP 200 and granted two
bundles into `common_core`:

| GiftBox | Contents |
| --- | --- |
| `GiftBox:gb_rmtoffer` | 800 `Currency:MtxPurchaseBonus`, `AthenaCharacter:cid_a_364_athena_commando_f_jade`, `AthenaBackpack:bid_964_jade`, `AthenaPickaxe:pickaxe_id_758_jadefemale`, `AthenaItemWrap:wrap_445_jade` |
| `GiftBox:gb_subscription_purchased` | `AthenaCharacter:character_goldenvalley`, `AthenaBackpack:backpack_goldenvalley`, `AthenaPickaxe:pickaxe_goldenvalley`, and three `CosmeticVariantToken:vtid_*_frozentouch_styleb` entries |

`QueryProfile` showed the three new `common_core` items immediately after the
call, and the response carried a `CatalogPurchase` notification. `athena` item
attributes (`creation_time`) timestamped the granted cosmetics at the moment of
the call.

## Exact successful request

```http
POST /fortnite/api/game/v2/profile/<accountId>/client/RedeemRealMoneyPurchases?profileId=common_core&rvn=-1
Authorization: bearer <Epic access token from external_auth/xbl_xtoken>
Content-Type: application/json

{
  "appStore": "MicrosoftStore",
  "authTokens": ["XBL3.0 x=<uhs>;<xsts-token>"],
  "receiptIds": [],
  "refreshType": "ForceAll",
  "verifierModeOverride": "DefaultToConfig",
  "purchaseCorrelationId": ""
}
```

The XSTS token was issued for Epic's internal relying party:

```
http://epic.155d4e70-988e-44e2-b3e6-f618581704b8/
```

## Authentication chain that worked

1. Microsoft device code on the **Live Connect v1** endpoint
   (`login.live.com/oauth20_connect.srf`) with the compressed Xbox client
   `000000004C12AE6F` and the `MBI_SSL` scope. The v2 `/consumers` endpoint
   rejects all legacy compressed client IDs (`AADSTS700016`).
2. `user.auth.xboxlive.com/user/authenticate` with `AuthMethod: RPS` and the
   raw MBI_SSL access token (no `d=` prefix).
3. `xsts.auth.xboxlive.com/xsts/authorize` with the Epic relying party above.
4. Epic `oauth/token`:

   ```
   grant_type=external_auth
   external_auth_type=xbl_xtoken
   external_auth_token=XBL3.0 x=<uhs>;<xsts-token>
   ```

   with `fortniteXboxGameClient` (`cfaa14c4…`). The login response contains no
   `authTokens`, which is fine: the XSTS header is used directly.

The disabled iOS client was the original blocker. Epic's Xbox clients are the
ones that accept `xbl_xtoken`; the XSX client also works. `xbl_token` with a
Microsoft access token also produced a valid Epic session, but the XSTS header
is what the redemption accepted.

## Store matrix

All calls used the same Epic session and the XSTS header unless noted.

| `appStore` | Result |
| --- | --- |
| `MicrosoftStore` | **200, `CatalogPurchase`, 3 items granted** |
| `EpicPurchasingService` | 200, `fullProfileUpdate`, no grants |
| `SamsungGalaxyAppStore` | 200, no grants (not Xbox) |
| `XboxLiveStore` | 400 `AppStore XBOX_LIVE doesn't have a valid RMT accessor` |
| `PlayStation4Store` | 500 |
| `PlayStation5Store` | 500 |
| `NintendoEShop` | 500 |
| `MicrosoftStore` + Epic access token | 500 |
| `XboxLiveStore` + any token | 400 accessor error |

The `XboxLiveStore` value from the extracted SDK enum is real, but the live
backend has no RMT accessor registered for `XBOX_LIVE`. Xbox purchases are
redeemed through `MicrosoftStore`.

## Platform token endpoint

`POST /account/api/public/account/{id}/platformToken/xbl/{clientId}` was a dead
end for this flow:

- Empty body: `400 json_payload_required`.
- `{"exchangeCode": "<XSTS or XBL3.0>"}`:
  `400 invalid_external_auth_token`.
- `{"exchangeCode": "<Microsoft authorization code>"}`: the code is consumed by
  Epic's web handler the moment the redirect loads, so by the time it can be
  copied it is already redeemed.
- `xbl_token` / `xbl_xtoken` path variants with a Microsoft token returned 500.

Since the redemption accepts the XSTS header directly, this endpoint is not
needed.

## Caveats

- One account, one purchase batch, one region. Results may differ by account
  state, entitlements, or backend configuration.
- `ForceAll` scans all pending purchases for the store; use `--receipt-id` to
  limit it to specific receipts of your own.
- A second `ForceAll` run is not a no-op in principle: it will grant anything
  else pending on the account. Do not loop it.
- The endpoint is private and unsupported. Behaviour can change without notice.
