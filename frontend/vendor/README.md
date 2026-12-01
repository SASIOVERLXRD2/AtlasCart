# Local Browser Dependencies

These pinned browser bundles are served locally; no npm build or CDN is needed.

| File | Upstream | Version | License |
| --- | --- | --- | --- |
| echarts.min.js | apache/echarts, npm echarts | 5.6.0 | Apache-2.0; see echarts.LICENSE and echarts.NOTICE |
| lucide.min.js | lucide-icons/lucide, npm lucide | 0.468.0 | ISC; see lucide.LICENSE |
| embla-carousel.umd.js | davidjerleke/embla-carousel, npm embla-carousel | 8.6.0 | MIT; see embla.LICENSE |

The official npm distributions are copied without source modifications. These
projects provide chart, icon and pointer/touch carousel implementations; this application uses
only local assets and validated API data. ECharts tooltips use rich text rather
than HTML. Upgrades should retain license files and run the chart, navigation,
carousel and responsive browser regression in `tests/test_browser.cjs`.

Registration uses the separate server-side BSD-3-Clause `captcha==0.7.1`
package (lepture/captcha). The image generator is reused; single-use storage,
expiry, client binding and request limits are enforced by the existing SQLite
API, not delegated to the image library. No third-party CAPTCHA or chart service
receives user data.

Carousel choice: Embla and Splide both provide MIT-licensed drag and autoplay
support. Embla's 17,946-byte dependency-free UMD bundle fits the existing
native DOM and local vendor layout; the application owns its two-second timer
and pause lifecycle. Drag physics, touch gestures and accidental-click
suppression remain upstream code. Version pinning avoids runtime CDN changes,
and the library does not send account or product data to an external service.
This is an adaptation review, not a full upstream security audit.

Nebula UI keeps both existing pins. Embla's [options](https://www.embla-carousel.com/docs/api/options)
and [methods](https://www.embla-carousel.com/docs/api/methods) cover pointer-driven
slides and immediate navigation when reduced motion is requested. The [chart size
guide](https://echarts.apache.org/handbook/en/concepts/chart-size/) and [API](https://echarts.apache.org/en/api.html)
cover measurable containers, resize and chart actions. ECharts stays on the
[Apache-licensed 5.6.0 source](https://github.com/apache/echarts/tree/5.6.0),
with local rich-text tooltips and Canvas rendering; no new library, CDN, or chart
implementation is needed. Later upstream tags do not require changing a runtime
dependency for the visual redesign.

Source: https://github.com/davidjerleke/embla-carousel/tree/v8.6.0
Distribution: https://unpkg.com/embla-carousel@8.6.0/embla-carousel.umd.js
SHA-256: `f05b5dbfe37d79b636b9db74ad04ed5e99b4bce369d781b0fb38b0b2ac619e66`.
