# LMS Placement & Security Architecture


## Why Engage MUST Open in a New Window (`target="_blank"`)

When configuring LTI 1.3 components or external tool links in an LMS (such as Open edX's `lti_consumer` XBlock, Canvas, or Moodle), operators **must** configure the component with **"Open in a new window/tab"** (`target="_blank"`) and **never inside an LMS iframe**.

This is an architectural requirement enforced by browser security standards, not an implementation limitation:

```
┌─────────────────────────────────────────────────────────────────────────────┐
│ 1. CROSS-SITE COOKIE PARTITIONING (CHIPS / ITP / ETP)                       │
│ Modern browsers (Chrome, Safari, Firefox) classify iframe content as        │
│ third-party. SameSite=Lax and SameSite=None cookies are partitioned or      │
│ blocked entirely. Django session cookies inside an iframe are discarded on  │
│ navigation, resulting in immediate session termination.                     │
└─────────────────────────────────────────────────────────────────────────────┘
                                      ▲
                                      │
┌─────────────────────────────────────────────────────────────────────────────┐
│ 2. IDENTITY PROVIDER FRAME-BUSTING (X-Frame-Options: DENY)                  │
│ Engage authenticates users via OAuth2 against Open edX. All compliant       │
│ Identity Providers emit `X-Frame-Options: DENY`                             │
│ and `Content-Security-Policy: frame-ancestors 'none'`. Browsers refuse to   │
│ render IdP login prompts inside iframes, rendering a blank or broken screen.│
└─────────────────────────────────────────────────────────────────────────────┘
                                      ▲
                                      │
┌─────────────────────────────────────────────────────────────────────────────┐
│ 3. FIRST-PARTY SESSION ISOLATION & DESKTOP/MOBILE RESPONSIVENESS            │
│ Top-level launches keep the first-party cookie context, avoid iframe        │
│ letterboxing, and let OAuth redirects return to Engage.                     │
└─────────────────────────────────────────────────────────────────────────────┘
```

### Detailed Rationale:

1. **Third-Party Cookie Deprecation & Partitioning**:
   Modern browser privacy safeguards—including **Chrome Privacy Sandbox (CHIPS)**, **Apple Safari Intelligent Tracking Prevention (ITP)**, and **Firefox Enhanced Tracking Protection (ETP)**—treat third-party iframes as potential tracking vectors. Cookies set inside an iframe without complex partitioning headers are stripped on subsequent requests. Because Engage relies on secure, HTTP-only session cookies (`SameSite=Lax`), embedding the application in an LMS iframe causes intermittent or total session loss.

2. **IdP Anti-Clickjacking Protections (Frame-Busting)**:
   When an unauthenticated user accesses Engage, the platform redirects them to the paired OAuth 2.0 identity provider (e.g., the Open edX LMS `/oauth2/authorize/` endpoint). Every modern Identity Provider emits `X-Frame-Options: DENY` (or `SAMEORIGIN`) and CSP `frame-ancestors 'none'` to protect user credentials against clickjacking. Browsers will refuse to load the login page inside an iframe, producing an unusable blank frame.

3. **Responsive UI & Mobile Usability**:
   Engage uses full-screen pages, modal dialogs, a navigation drawer and data tables. Confining the interface to an embedded courseware iframe produces severe letterboxing, double scrollbars, broken viewport units (`100vh`), and unusable mobile experiences.

## Framing Detection & Safe Degradation

While Engage strictly sets `X-Frame-Options: DENY` on all standard application views and restricts LTI endpoints to verified LMS origins (`Content-Security-Policy: frame-ancestors <lms-hosts>`), course authors occasionally misconfigure LTI blocks to render inline.

To protect user experience and prevent silent authentication failure, Engage implements automated framing detection in `engage.lti.views.launch_view`:

1. **Presentation Target Inspection**: During the LTI 1.3 launch handshake, Engage parses the `https://purl.imsglobal.org/spec/lti/claim/launch_presentation` claim for `document_target`.
2. **Direct Redirect for Top-Level Launches**: If `document_target == "window"`, the backend immediately issues an HTTP 303 See Other redirect to the destination URL.
3. **Graceful Landing Card for Inline Iframes**: If the LMS forces inline presentation (`document_target != "window"`), Engage renders an accessible, high-contrast intermediate launch card (`lti/launch_landing.html`) with an explicit **"Open Engage in a new tab"** button. The page opens that tab itself when the browser allows it, and then shows "Engage opened in a new tab" instead of the button, so the single-use link is never requested twice.
4. **Cryptographic Correlation Binding**: The button link incorporates a single-use cryptographically random correlation token (`?c={correlation}`). When opened in a new tab, Engage validates this token against the browser's correlation cookie before consuming the pending launch, preventing token replay, CSRF, and launch hijacking.
5. **Back to Course**: when a launch sends no `launch_presentation.return_url` (Open edX new-window launches do not), an Open edX registration gets a courseware link built from its issuer and the course key, `<issuer>/courses/<course key>/courseware/`. Other platforms show **Back to course** only when they send a return URL.
