# AUTH-003 — alpha.26 (partial, provider approval pending)

The documented Yandex OAuth device authorization is exposed in the settings UI, using the existing authenticated start/poll/cancel endpoints. A user code is shown; the device code and tokens remain server-side. The UI polls at the interval provided by the server, stops on completion/cancel/expiry, and reports errors. No callback domain is needed for device authorization.

An operator-owned, registered OAuth application with appropriate service permissions must be configured using the existing environment variables. A confidential client secret must not be embedded in the distributed image or committed. The previous third-party identifier is rejected in all three OAuth flows, including implicit authorization; existing stored tokens are not deleted or changed during startup. The former mobile redirect is rejected. Manual import of legitimately obtained, authorized tokens remains supported. A successful OAuth response is not proof of permission to export books. No public Yandex Books export API or applicable scope has been verified; the public out-of-box login remains blocked. No automatic refresh yet. No database schema change.

Official references:
- https://www.yandex.ru/dev/id/doc/ru/codes/screen-code-oauth
- https://yandex.com/dev/id/doc/ru/register-api
- https://yandex.ru/legal/yandex_books_termsofuse/ru/

Synthetic tests exercise session binding, code expiry/polling behavior, refusal to use the old identifier, and preservation of existing credentials. Real provider approval, book API permissions, UI acceptance and fresh install remain outstanding. Do not treat successful OAuth alone as entitlement or permission for export.
