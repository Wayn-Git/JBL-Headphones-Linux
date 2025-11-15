# JBL Design Language & Visual Identity Research

> **Research and implementation reference**  
> Researched: 26 November 2026  
> Scope: JBL's public-facing brand identity, campaign art direction, e-commerce patterns, product UI references, and a practical design system inspired by the evidence.

---

## 0. How to use this document

This document combines three kinds of information. Keep them separate when implementing a design:

- **Documented**: explicitly described by JBL's creative partners, campaign teams, designers, award entries, or JBL's own current storefront.
- **Observed**: visible patterns in the cited campaigns, lookbooks, product pages, and app references.
- **Recommended**: implementation choices proposed here to translate the brand's visual character into a usable website, app, dashboard, or design system. These are not claims about confidential JBL specifications.

There is no publicly accessible, comprehensive current JBL corporate design-system PDF in the sources reviewed. The exact current corporate type family, official digital colour tokens, spacing scale, radii, and motion curves could not be independently verified. Treat numerical tokens in this guide as **working values**, not official brand standards.

The most useful distinction is between:

1. **JBL's core identity**: the recognisable brand assets and personality.
2. **Campaign art direction**: a flexible visual expression created for a particular product, audience, music culture, or moment.
3. **Digital product UI**: the functional interface patterns used in shopping and device-control experiences.

A faithful interpretation should preserve the first, learn from the second, and adapt the third to the task.

## 1. Executive summary

JBL's visual language combines high-energy brand recognition with a practical product-first communication style. Its identity is loud when it needs to be loud, but it is not permanently loud everywhere. The strongest recurring signals are:

- A compact, instantly recognisable JBL mark, commonly presented as white artwork inside a saturated orange-red square.
- High contrast between orange-red, black, and white.
- Bold, direct typography with strong scale contrast.
- A confident, youthful, expressive and culturally engaged brand personality.
- Graphic devices derived from the logo, particularly the exclamation mark and rectangular forms.
- Product-led compositions that make the device, its features, and its use case easy to understand.
- Campaigns that adapt to music genres and subcultures while retaining recognisable JBL cues.
- Digital interfaces that organise product features into clear, quickly scannable controls.

The central design principle:

> **Make the brand recognisable at a glance, then make the information effortless to use.**

This balance matters. A JBL-inspired landing page can be expressive and oversized. A headphone settings screen should be calm, clear, and controlled.

## 2. Brand foundations and personality

### 2.1 Brand idea

JBL's creative partner Creatris describes its identity evolution as giving JBL new meaning as a **"True Original"**: boldly expressive and purposefully playful. The project covered brand strategy, consumer insights, visual identity, messaging, stewardship, and training, with the stated aim of extending the brand across product categories and geographies while retaining cohesion. [1]

A separate JBL strategy case study from G=mc² describes work to make the brand more meaningful to Gen Z. The work included studying user-generated content across Europe, North America, and APAC, articulating a purpose around **making voices heard**, and identifying subcultures where audio has a meaningful role. The agency reports that the resulting campaign direction led into **Dare to Listen**. [2]

These sources suggest that JBL's personality is not simply “loud audio hardware.” It is also about identity, self-expression, music culture, and people using sound to express who they are.

### 2.2 Personality attributes

| Attribute | What it means visually | What it should not become |
|---|---|---|
| Expressive | Strong scale, colour, personality, memorable graphic moments | Random decoration on every screen |
| Playful | Unexpected crops, rhythm, witty copy, flexible campaign graphics | Childish UI or gimmicky animations |
| Original | Distinctive art direction and confident creative choices | Novelty without a reason |
| Energetic | Movement, contrast, music-led imagery, assertive headlines | Constant visual noise |
| Accessible | Direct language, clear controls, visible product benefits | Oversimplified product information |
| Product-confident | High-quality product photography and specific feature communication | Generic lifestyle imagery replacing the product |

### 2.3 Brand voice

**Recommended writing characteristics**, based on JBL's visible campaign language:

- Direct, active, and confident.
- Short headlines with a clear point of view.
- Emotion and culture alongside concrete product benefits.
- Everyday language rather than dense technical prose.
- Product claims that are specific and supportable.

Useful headline patterns:

- A short action: `Dare to Listen.`
- A confident statement: `First Doesn't Follow.`
- A product promise: `Sound that moves with you.`
- A feature-led statement: `Your music. Your settings. Your sound.`

Avoid inventing product claims such as battery duration, waterproof ratings, noise-cancellation performance, or audio specifications. Use only verified product data.

## 3. Logo and brand marks

### 3.1 Primary mark

JBL's most recognisable consumer-facing mark is the stylised JBL lettering and exclamation-point symbol, usually contained in a square orange-red field with white artwork. The mark is highly compact and relies on a strong silhouette.

**Implementation guidance**:

- Use official, approved logo artwork whenever possible.
- Prefer the supplied vector/SVG artwork for web and application interfaces.
- Preserve its original proportions and internal spacing.
- Do not typeset “JBL” in a similar-looking font and present it as the official logo.
- Do not redraw the exclamation mark or construct a substitute from generic shapes.
- Do not add shadows, strokes, gradients, bevels, or perspective effects to the logo.
- Use an approved monochrome or reversed version only when the asset is supplied for that purpose.
- Keep clear space around the mark. When the official clear-space specification is unavailable, use a generous visual margin rather than placing nearby text against it.

A historical JBL design case study by former HARMAN design director David Zweig documents the creation of a JBL style guide and shows historical logo and e-commerce applications. It is useful as a reference, but it should not be mistaken for a current asset specification. [3]

### 3.2 Logo-derived graphic devices

JBL's graphic language has used the logo's punctuation and geometry as flexible campaign assets.

| Device | Documented use | How to apply it |
|---|---|---|
| Exclamation mark | Oversized and cropped as a diagonal graphic in the 2023 lookbook; reused as a textural element in the 2024 lookbook [4] | Use as a large-scale campaign graphic, crop, watermark, or compositional anchor |
| Repeated rectangle | A triple-rectangle motif in the 2025 lookbook, described as symbolising sound radiating from JBL speakers [4] | Build rhythm, repetition, dividers, motion sequences, or a restrained background pattern |
| Square logo block | Recurring brand signature | Use as a clear brand anchor rather than a decorative stamp on every component |
| Cropping | Campaign layouts use oversized marks and graphic forms that extend beyond the canvas [4] | Crop deliberately at edges to create direction and energy; never crop the actual logo in a way that damages legibility |

These devices are **campaign tools**, not mandatory interface elements. Avoid placing an exclamation mark or three rectangles in every card, button, and page section. Their value comes from selective use.

## 4. Colour system

### 4.1 Core identity colours

The most recognisable combination is orange-red, black, and white. Public logo libraries and logo-analysis sites commonly measure the orange-red mark around `#FF3300`; another colour-reference site lists `#FF4713` as an estimated value and explicitly notes that the exact value is not published in JBL guidelines. These sources are measurements or estimates, not an official current colour specification. [5][6][7]

For a practical digital recreation, use the following starting point and test against an official logo asset before production:

| Token | Working value | Role | Confidence |
|---|---:|---|---|
| JBL orange-red | `#FF3300` | Primary brand accent, logo field, campaign moments | Approximate sampled value; not confirmed as official specification |
| Alternate sampled orange-red | `#FF4713` | Alternate reference found in public colour catalogues | Third-party estimate; do not mix arbitrarily |
| Black | `#000000` | High-contrast text, dark campaign fields | Core neutral |
| White | `#FFFFFF` | Reversed logo artwork, negative space, light surfaces | Core neutral |

**Do not treat `#FF3300` and `#FF4713` as two official brand colours.** They are two values reported by different third-party references. Pick one working value for a project, compare it with authorised logo artwork, and use a single consistent value in the final token set.

### 4.2 Supporting digital neutrals

The following values are proposed UI neutrals, not documented JBL corporate swatches:

| Token | Hex | Suggested use |
|---|---:|---|
| `neutral-950` | `#0A0A0A` | Main dark canvas |
| `neutral-900` | `#171717` | Dark elevated surface |
| `neutral-800` | `#262626` | Secondary dark surface, separators |
| `neutral-700` | `#3A3A3A` | Borders on dark surfaces |
| `neutral-600` | `#666666` | Muted icons/text on light surfaces |
| `neutral-500` | `#858585` | Muted metadata on dark surfaces |
| `neutral-300` | `#D6D6D6` | Subtle light borders |
| `neutral-200` | `#EAEAEA` | Disabled or quiet surface |
| `neutral-100` | `#F5F5F5` | Light page background |
| `neutral-0` | `#FFFFFF` | Main light surface |

### 4.3 Campaign colour flexibility

JBL campaign art direction can expand beyond the core orange-red/black/white palette when the creative concept calls for it. The 2024 lookbook is described as using a fuller, more expressive JBL palette. The JBL Authentics campaign created different graphic identities for Hip-Hop, K-Pop, Funk & Soul, and Pop, each with its own customised font, colour, and graphic icons. [4][8]

The practical rule is:

- Keep the brand anchor recognisable.
- Let campaign colours support the product, audience, music genre, or story.
- Do not assume every JBL experience must be entirely orange, black, and white.
- Do not introduce unrelated neon gradients merely to make an interface look “audio-tech.”

### 4.4 Recommended colour roles

| Semantic token | Light theme | Dark theme | Notes |
|---|---|---|---|
| `brand` | `#FF3300` | `#FF3300` | Use for key actions and identity moments |
| `background` | `#FFFFFF` | `#0A0A0A` | Keep large areas neutral |
| `surface` | `#F5F5F5` | `#171717` | Cards, panels, controls |
| `surface-raised` | `#FFFFFF` | `#262626` | Dialogs and elevated panels |
| `text-primary` | `#0A0A0A` | `#FFFFFF` | Main readable text |
| `text-secondary` | `#555555` | `#B8B8B8` | Supporting text |
| `border` | `#D6D6D6` | `#3A3A3A` | Dividers and outlines |
| `focus` | `#0A0A0A` | `#FFFFFF` | Visible focus indicator; use a dual-ring if needed |
| `success` | `#176B3A` | `#63C98B` | Functional status, not brand identity |
| `warning` | `#8A5200` | `#FFC266` | Functional status, not brand identity |
| `danger` | `#B42318` | `#FF8078` | Functional status, not brand identity |

### 4.5 Contrast and accessibility

Approximate WCAG contrast ratios calculated from the working colours:

| Foreground | Background | Contrast | Guidance |
|---|---|---:|---|
| `#000000` | `#FF3300` | 5.73:1 | Passes WCAG AA for normal text |
| `#FFFFFF` | `#FF3300` | 3.67:1 | Suitable for large text only; not normal-size body copy |
| `#FFFFFF` | `#000000` | 21:1 | Strong contrast |
| `#000000` | `#FFFFFF` | 21:1 | Strong contrast |
| `#FFFFFF` | `#171717` | 17.93:1 | Strong contrast |

For small text on JBL orange-red, use black rather than white. Do not assume white-on-orange is accessible for every button label, caption, or paragraph. Always recheck contrast after changing the orange value.

## 5. Typography

### 5.1 What is known

The public campaign and lookbook material consistently demonstrates bold, high-impact typography, but the reviewed public sources do **not** identify one definitive current corporate font family for all JBL applications. The 2024 lookbook is described as using oversized, high-impact type. The 2025 lookbook is described as using bold, confident typography. JBL Authentics campaign artwork used custom genre-specific type treatments. [4][8]

Therefore:

- The JBL logo lettering is custom artwork, not a font recommendation.
- A campaign's display face may be specific to that campaign or music genre.
- The font stack below is a practical approximation for a new digital product, not the official JBL corporate typeface.

### 5.2 Recommended digital font pairing

| Role | Suggested font | Weight | Characteristics |
|---|---|---:|---|
| Display / hero | Archivo Black | 400 (designed heavy) | Dense, confident, high-impact headings |
| Alternative display | Anton | 400 | Condensed, poster-like headlines; use selectively |
| UI / body | Inter | 400–500 | Clear, neutral and efficient interface text |
| UI emphasis | Inter | 600–700 | Navigation, buttons, card titles, labels |
| Numeric data | Inter or tabular sans with `font-variant-numeric: tabular-nums` | 500–600 | Prices, durations, battery values, settings |

For a less condensed, more contemporary product interface, use **Inter throughout** and reserve Archivo Black for promotional headings. Avoid using a display font for long paragraphs, technical descriptions, accessibility labels, or controls.

### 5.3 Type scale

Suggested desktop scale. Values are implementation defaults, not JBL-published measurements.

| Token | Size / line height | Weight | Typical use |
|---|---|---:|---|
| `display-xl` | 88 / 88 px | 800–900 | Campaign hero, short headline only |
| `display-lg` | 64 / 66 px | 800–900 | Landing-page hero |
| `display-md` | 48 / 52 px | 800–900 | Section opener |
| `heading-xl` | 36 / 42 px | 700–800 | Major section title |
| `heading-lg` | 28 / 34 px | 700 | Product category title |
| `heading-md` | 22 / 28 px | 650–700 | Card or settings group title |
| `heading-sm` | 18 / 24 px | 600–700 | Subsection title |
| `body-lg` | 18 / 28 px | 400 | Introductory copy |
| `body-md` | 16 / 24 px | 400 | Main body text |
| `body-sm` | 14 / 20 px | 400 | Supporting copy |
| `label` | 12 / 16 px | 600 | Metadata and small labels |
| `micro` | 11 / 14 px | 600 | Use sparingly; never for essential instructions |

### 5.4 Typography rules

- Use uppercase for short, high-impact headlines, not every sentence.
- Keep display headlines compact. Two to six words often work better than a long slogan.
- Use tight tracking for large display text; use neutral or slightly open tracking for small uppercase labels.
- Avoid overly tight line-height on multi-line headings where counters or descenders collide.
- Prefer sentence case for settings, navigation, and instructional UI.
- Keep body copy comfortable to scan. A 45–75 character line length is a useful desktop target.
- Do not use multiple display fonts in one product interface unless a campaign concept genuinely requires it.

## 6. Layout and composition

### 6.1 Core composition principles

JBL marketing material makes room for visual impact, while retail pages and product interfaces prioritise finding, comparing, and understanding products. The current India storefront exposes clear product category navigation, a product-led promotional area, pricing and offer information, and a technology/feature section. [9]

Translate this into the following layout principles:

1. **Clear hierarchy**: the product or message is immediately obvious.
2. **Controlled asymmetry**: use an off-centre headline or image when it improves energy and direction.
3. **Large-scale contrast**: pair a large headline with compact functional details.
4. **Product visibility**: show the product at a useful size and angle.
5. **Scannable information**: use short headings, concise feature descriptions, and clearly grouped specifications.
6. **Intentional negative space**: bold composition still needs breathing room.

### 6.2 Grid and spacing recommendations

Suggested foundation for a responsive digital design:

| Token | Value | Use |
|---|---:|---|
| `space-1` | 4 px | Icon/text micro-gap |
| `space-2` | 8 px | Compact control gap |
| `space-3` | 12 px | Small component spacing |
| `space-4` | 16 px | Standard internal padding |
| `space-5` | 20 px | Related control groups |
| `space-6` | 24 px | Card padding / section sub-gap |
| `space-8` | 32 px | Section spacing |
| `space-10` | 40 px | Large component gap |
| `space-12` | 48 px | Compact section separation |
| `space-16` | 64 px | Major section separation |
| `space-20` | 80 px | Hero and editorial spacing |
| `space-24` | 96 px | Large desktop section spacing |

Responsive grid suggestion:

- Desktop: 12 columns, 24 px gutters, max content width around 1280 px.
- Tablet: 8 columns, 20 px gutters.
- Mobile: 4 columns, 16 px gutters.
- Keep the text measure narrower than the full image or hero container.
- On small screens, reduce oversized display type before reducing body text below readable sizes.

These are neutral implementation values. Adjust the system to the product and content density rather than treating them as a rigid brand rule.

### 6.3 Common page structures

**Campaign landing page**

- Minimal navigation.
- Large campaign statement.
- Large image, product, or human subject.
- One primary call to action.
- Product or story proof points.
- Related campaign or product content.

**E-commerce category page**

- Clear product category navigation.
- Campaign or category hero.
- Filters and sorting placed where users expect them.
- Consistent product cards with image, name, key feature, price, and action.
- Promotional claims separated from core product specifications.

**Product detail page**

- Product name and primary image near the top.
- Price, availability, variants, and purchase action easy to locate.
- Key benefits before long technical detail.
- Product gallery with useful angles and detail shots.
- Clear sections for specifications, what's in the box, compatibility, support, and warranty.

**Device-control dashboard**

- Current device identity and connection state at the top.
- Daily-use controls first.
- Related controls grouped together.
- Clear selected states and immediate feedback.
- Advanced or infrequent settings progressively disclosed.

## 7. Product UI and interaction patterns

### 7.1 Evidence from JBL Headphones app

The iF Design entry for the JBL Headphone app describes a 2022 UI/UX update that simplified the app structure and represented daily-used product features as clean, organised control cards. The aim was to let users see and control available product features at a glance. It mentions Adaptive ANC, leakage compensation, ear-canal compensation, voice assistant, ambient sound control, gestures, and guidance. [10]

This is a useful reference for **functional UI**, but it is a dated award entry and should not be treated as a complete specification of the current JBL Headphones or JBL One applications.

### 7.2 Recommended interaction principles

- Put the most frequently used controls first.
- Group controls by the job the user is trying to do, not by internal engineering categories.
- Show the current state in plain language.
- Make selected, disabled, loading, unavailable, and disconnected states visually distinct.
- Give immediate visual feedback after a user changes a setting.
- Keep advanced settings accessible without crowding the default screen.
- Explain unfamiliar audio features with concise helper text or a contextual guide.
- Avoid making every setting a large decorative card. Use cards when they create a useful grouping.

### 7.3 Component guidance

| Component | Recommended visual treatment | Behaviour |
|---|---|---|
| Primary button | JBL orange-red fill, black label where contrast-tested; compact shape | Clear hover, pressed, disabled and focus states |
| Secondary button | Neutral surface with strong text and border | Lower visual priority than primary action |
| Text link | Underline or distinct colour treatment | Visible keyboard focus |
| Product card | Neutral background, large image, clear product metadata | Whole-card click only if the interaction is unambiguous; preserve separate actions where needed |
| Control card | Neutral surface, clear title and current value | Direct access to one coherent setting group |
| Toggle | High-contrast track and thumb; visible on/off label when useful | State change should be immediate and reversible |
| Slider | Clear track, thumb, value, and accessible label | Support keyboard and pointer input |
| Filter chip | Neutral outline or fill; selected state can use brand accent | Selected state must not rely on colour alone |
| Status badge | Small and restrained | Reserve colour for meaningful status, not decoration |
| Modal / dialog | Neutral surface, strong title and clear close action | Use only for a focused task or important confirmation |

### 7.4 Buttons and controls

Suggested starting dimensions:

- Small control: 32–36 px high.
- Default control: 40–44 px high.
- Large CTA: 48–52 px high.
- Minimum interactive target: 44 × 44 px where practical.
- Border radius: 4–8 px for a crisp, product-oriented interface.
- Focus ring: 2 px with a 2 px offset, chosen for contrast against the surface.

These measurements are proposed UI defaults, not recovered JBL specifications.

## 8. Photography, product rendering, and imagery

### 8.1 Product photography

Product pages should make the hardware easy to understand. A supplier-facing e-commerce guide for JBL products shows the expected image roles for headphones: a primary selling shot, alternate angles, close-up detail, accessories, and a packaging/campaign/lifestyle image. [11]

Recommended product image sequence:

1. **Hero / selling shot**: the full product, clear silhouette, clean background.
2. **Front or three-quarter angle**: establishes overall shape and proportions.
3. **Side or detail angle**: shows controls, materials, ports, cushions, drivers, or construction.
4. **In-use image**: communicates scale and context.
5. **Accessories / what's included**: removes purchase uncertainty.
6. **Packaging**: only when packaging is relevant to the purchase.

Product image rules:

- Keep the product's real shape, materials, proportions, and colours accurate.
- Use controlled studio lighting and readable separation from the background.
- Avoid fake reflections, excessive bloom, and over-processed textures.
- Do not obscure product controls, ports, logos, or key surfaces with graphic overlays.
- Use a consistent crop and visual scale across product-card grids.
- Provide descriptive alt text for meaningful product images.

### 8.2 Lifestyle and campaign photography

JBL's brand work places audio within culture and self-expression. The Gen Z strategy work explicitly considered how people express themselves and the subcultures where audio matters. [2] Its Authentics campaign translated four music genres into separate graphic identities. [8]

Recommended art direction:

- Photograph people in credible music-listening, performance, creative, or social contexts.
- Capture genuine expression and movement rather than generic stock-photo posing.
- Use location, lighting, styling, and composition to support the product story.
- Let campaign subjects and music cultures have their own identity; do not reduce every audience to the same orange studio scene.
- Keep product visibility intentional. If the product is central to the story, it must be easy to recognise.

### 8.3 Image treatment

| Treatment | Use |
|---|---|
| Clean studio cutout | Product listing, comparison, technical product story |
| Dark studio image | Premium or performance-led product feature |
| High-key image | Clear retail presentation and light product surfaces |
| Human-centred lifestyle image | Culture, self-expression, listening, social context |
| Graphic/illustrated campaign image | Genre, event, seasonal, or artist-led storytelling |
| Texture or halftone | Selective campaign texture, not a default UI background |

## 9. Motion and animation

Public lookbook descriptions refer to graphic rhythm and the use of repeated rectangular forms to evoke sound radiating from a speaker. [4] That supports motion based on rhythm, repetition, and controlled emphasis, but does not establish a published JBL motion specification.

Recommended motion language:

- Use quick, purposeful transitions for interface state changes.
- Use more expressive motion for campaign moments, hero sections, and branded transitions.
- Use repetition or directional movement to suggest pulse and rhythm.
- Keep product movement physically believable. Avoid exaggerated floating or elastic motion that makes hardware feel weightless.
- Do not animate every element. Motion should establish hierarchy or communicate state.
- Respect `prefers-reduced-motion` and provide a reduced-motion experience.

Suggested timing tokens:

| Token | Duration | Use |
|---|---:|---|
| `motion-fast` | 120 ms | Hover, pressed, small state change |
| `motion-standard` | 180 ms | Menus, toggles, tabs, small panels |
| `motion-emphasis` | 280 ms | Dialog entry, card expansion |
| `motion-campaign` | 500–800 ms | Hero reveals, editorial transitions; use sparingly |

Suggested easing:

- UI: `cubic-bezier(0.2, 0, 0, 1)`
- Enter: `cubic-bezier(0, 0, 0.2, 1)`
- Exit: `cubic-bezier(0.4, 0, 1, 1)`

These are recommended values, not official JBL motion tokens.

## 10. Digital design directions

The identity can be expressed differently depending on the product. Do not force campaign art direction onto a control interface.

### 10.1 JBL-inspired marketing website

- Strong orange-red brand moments, balanced by black and white.
- Large editorial headlines and product photography.
- Campaign-specific graphic devices used selectively.
- Short, confident copy.
- Clear navigation and clear purchase paths.
- Product benefits and technical proof separated into scannable sections.

### 10.2 JBL-inspired desktop or mobile app

- Mostly neutral surfaces.
- Orange-red reserved for key actions, active states, and identity moments.
- Bold typography only for top-level headings.
- Compact and clear controls.
- Cards used to group settings, not to decorate every item.
- Clear device state, feature state, and feedback.

### 10.3 JBL-inspired editorial / campaign microsite

- A distinct campaign concept can lead the visual direction.
- Use an oversized mark or repeated shape to create visual rhythm.
- Bring in genre-specific colour or typography only when the story calls for it.
- Let imagery and copy carry the campaign; avoid layering every brand device at once.

## 11. Do and don't

### Do

- Use the official JBL logo asset.
- Use orange-red as a recognisable accent and campaign colour.
- Pair the accent with strong black/white contrast.
- Use bold display type for short, meaningful headlines.
- Prioritise product clarity and accurate product imagery.
- Use logo-derived geometry as a selective graphic device.
- Adapt campaign art direction to a particular audience or music culture.
- Keep settings and e-commerce interactions simple and scannable.
- Check colour contrast and keyboard accessibility.

### Don't

- Claim a guessed typeface or sampled hex value is the official brand specification.
- Rebuild the JBL logo with a regular font.
- Turn every background, card, border, and button orange.
- Use white small text on orange-red without a contrast check.
- Use a different neon gradient on every section.
- Add glassmorphism, glowing blobs, and elaborate blur effects by default.
- Put oversized typography into dense control screens.
- Use decorative exclamation marks and triple rectangles everywhere.
- Use generic stock imagery that has no believable connection to music or the product.
- Invent specifications, certifications, product capabilities, or performance claims.

## 12. Starter design tokens

The following tokens are a practical starting point for a JBL-inspired digital project. They deliberately distinguish core identity references from implementation values.

```css
:root {
  /* Brand reference: approximate public logo colour measurement.
     Verify against approved current artwork before production. */
  --jbl-brand: #FF3300;

  /* Neutrals: proposed digital UI palette, not official JBL swatches. */
  --jbl-ink: #0A0A0A;
  --jbl-black: #000000;
  --jbl-charcoal: #171717;
  --jbl-surface-dark: #262626;
  --jbl-muted-dark: #858585;
  --jbl-border-dark: #3A3A3A;
  --jbl-border-light: #D6D6D6;
  --jbl-surface-light: #F5F5F5;
  --jbl-white: #FFFFFF;

  /* Semantic light theme */
  --color-bg: var(--jbl-white);
  --color-surface: var(--jbl-surface-light);
  --color-surface-raised: var(--jbl-white);
  --color-text: var(--jbl-ink);
  --color-text-muted: #555555;
  --color-border: var(--jbl-border-light);
  --color-accent: var(--jbl-brand);

  /* Typography: suggested substitutes, not a verified official font. */
  --font-display: "Archivo Black", "Arial Black", Impact, sans-serif;
  --font-ui: Inter, "Helvetica Neue", Arial, sans-serif;

  /* Spacing */
  --space-1: 4px;
  --space-2: 8px;
  --space-3: 12px;
  --space-4: 16px;
  --space-6: 24px;
  --space-8: 32px;
  --space-12: 48px;
  --space-16: 64px;

  /* Shape: proposed component defaults */
  --radius-control: 6px;
  --radius-card: 8px;
  --radius-panel: 12px;

  /* Motion: proposed interaction defaults */
  --duration-fast: 120ms;
  --duration-standard: 180ms;
  --duration-emphasis: 280ms;
  --ease-standard: cubic-bezier(0.2, 0, 0, 1);
}
```

### 12.1 Tailwind-style mapping

```js
// Example token mapping. Adapt to the project's Tailwind version/configuration.
const jblTheme = {
  colors: {
    jbl: {
      DEFAULT: "#FF3300",
      black: "#000000",
      ink: "#0A0A0A",
      charcoal: "#171717",
      surface: "#262626",
      light: "#F5F5F5",
      white: "#FFFFFF",
    },
  },
  fontFamily: {
    display: ['"Archivo Black"', '"Arial Black"', "Impact", "sans-serif"],
    sans: ["Inter", "Helvetica Neue", "Arial", "sans-serif"],
  },
  borderRadius: {
    control: "6px",
    card: "8px",
    panel: "12px",
  },
};
```

## 13. Example design recipes

### Recipe A: Brand-led hero

- Background: `#FF3300` or black.
- Headline: Archivo Black, 64–88 px desktop, tight line-height.
- Supporting copy: Inter, 16–18 px.
- Image: large product cutout or expressive, relevant lifestyle photography.
- CTA: black text on orange-red when using the orange fill; verify contrast.
- Graphic device: one oversized exclamation-mark-inspired form or repeated rectangle motif, not both by default.

### Recipe B: Product detail page

- Background: white or very light neutral.
- Product image: large, clean, accurate, consistent crop.
- Product name: Inter 600–700 or restrained display type.
- Price and purchase CTA: visible without scrolling where practical.
- Product benefits: three to five concise, verifiable points where appropriate.
- Specs: grouped into a readable table or sections.
- Accent: orange-red for primary action, selected state, or small emphasis.

### Recipe C: Audio-device control screen

- Background: charcoal or white, depending on theme.
- Device name and connection state near the top.
- Core controls grouped in a small number of clear panels.
- Selected state visibly distinct.
- Orange-red used for active controls, not as a full-screen fill.
- Advanced controls hidden behind a clear disclosure or secondary page.
- Provide text labels and accessible values for every control.

## 14. Research notes and evidence map

| Finding | Evidence | Confidence / caveat |
|---|---|---|
| JBL's evolved identity is described as bold, expressive and purposefully playful | Creatris identity case study [1] | High; direct creative partner description |
| The brand work considered self-expression, Gen Z and music subcultures | G=mc² case study [2] | High; direct strategy partner description |
| The 2023, 2024 and 2025 lookbooks use different JBL-derived motifs | Lookbook designer's project page [4] | High; direct designer description |
| 2025 triple-rectangle motif represents sound radiating from JBL speakers | Lookbook designer [4] | High; specific to this lookbook direction |
| Authentics campaign used genre-specific fonts, colours and icons | Campaign designer's case study [8] | High; direct designer description |
| Current JBL India storefront prioritises category navigation, product offers and feature explanation | Official JBL India store [9] | High; direct observation of current storefront at research time |
| JBL Headphone app used simplified feature cards and at-a-glance controls in a 2022 redesign | iF Design award entry [10] | High for that 2022 app project; not a current app specification |
| JBL orange is exactly `#FF3300` | Third-party logo measurement [5][6] | Medium-low; sampled artwork, not a published official token |
| JBL's current corporate typeface is Archivo Black or Inter | No supporting official evidence | Not established; fonts in this document are suggested substitutes |
| All JBL interfaces use a fixed radius, spacing or motion scale | No public source found | Not established; tokens are recommendations |

## 15. Source list

The sources below were reviewed for this document. Priority was given to direct creative-partner material, designer case studies, JBL's own storefront, and design-award documentation. Third-party colour catalogues are treated as approximate measurements only.

1. **Creatris — “Tuning into culture” (JBL identity work)**  
   https://www.creatris.co/work/tuning-into-culture  
   Direct creative-partner account of JBL's identity evolution, personality, messaging, and global brand stewardship.

2. **G=mc² — “Crafting a new narrative for Gen Z audio”**  
   https://www.gmc2.com/work/jbl/  
   Strategy case study covering audience research, self-expression, the “to make voices heard” purpose, and the “Dare to Listen” campaign direction.

3. **David Zweig — JBL brand and design history**  
   https://www.davidzweig.me/jbl  
   First-person design case study from a former HARMAN design director, including historical JBL style-guide imagery and e-commerce work. Historical material, not current guidelines.

4. **Kelsey Fritsch — JBL Lookbook (2023, 2024, 2025)**  
   https://www.kelseyfritsch.com/jbl-lookbook  
   Designer's description of each annual lookbook, including the exclamation-mark and triple-rectangle graphic motifs.

5. **Brandmarks — JBL brand assets and measured colour**  
   https://brandmarks.dev/c/jbl/  
   Public logo artwork reference with a measured `#FF3300` value. Measurement may differ from official production specifications.

6. **LogoLabs — JBL logo colour analysis**  
   https://www.logolabs.org/logos/jbl  
   Third-party logo analysis and colour sampling. Useful as a measurement reference, not a source of official brand standards.

7. **BrandColorCode — JBL colour reference**  
   https://brandcolorcode.com/jbl  
   Lists `#FF4713` as a closest estimated value and states that exact values were not supplied in the official brand guidelines. Included to show why sampled values should be treated cautiously.

8. **Andrea Fossa — JBL Authentics campaign design**  
   https://andreafossa.com/Work-JBL-AUTHENTICS  
   Designer's case study describing four genre-specific graphic identities for Hip-Hop, K-Pop, Funk & Soul, and Pop, each with customised type, colour, and icons.

9. **JBL India — Official store**  
   https://in.jbl.com/  
   Current storefront reference for category navigation, product merchandising, retail information, and feature-led content. Storefront content and merchandising can change by region and date.

10. **iF Design — JBL Headphone app (2022)**  
    https://ifdesign.com/en/winner-ranking/project/jbl-headphone-app/341309  
    Award entry describing the simplified feature-card structure and controls for the 2022 app release.

11. **John Lewis supplier e-commerce guidelines — Tech image suite**  
    https://www.jlpsuppliers.com/~/media/Files/J/jlp-supplier-help/supplier/product-launch/john-lewis-ecomm-brand-guidelines-2025.pdf  
    A retailer's image requirements featuring JBL headphones. Useful for understanding product-shot roles; not a JBL-owned brand guide.

12. **HARMAN / JBL — About JBL (PDF reference)**  
    https://www.snapav.com//dx/api/dam/v1/collections/0149d096-f0fb-4098-bb2b-8f02ec615372/items/1aaccfa5-4b54-47e9-8ec8-1c073eea0339/renditions/d6eb951e-40ce-44b7-825f-e09ddf667fa7?binary=true  
    Corporate-facing JBL Professional material showing brand presentation and product context.

13. **MediaNews4U — JBL “First Doesn't Follow” campaign (India, 3 July 2025)**  
    https://www.medianews4u.com/jbl-launches-first-doesnt-follow-campaign-to-celebrate-originals-and-trailblazers/  
    Campaign coverage describing the brand's originality-led positioning and digital-first/print execution in India.

14. **Andrea Fossa / campaign reference — JBL Authentics**  
    https://lbbonline.com/news/campaign-from-audio-brand-jbl-offers-a-speaker-for-every-authentic-you  
    Campaign context for the “Authentic sound. Authentic you” product platform.

15. **JBL Sonic Stories — Behance campaign project**  
    https://www.behance.net/gallery/141860557/JBL-Sonic-Stories-Campaign  
    Art-direction reference for a social campaign using typography, colour, halftone, and talent-led storytelling. Campaign-specific rather than a global identity rule.

---

## 16. Final implementation checklist

Before approving a JBL-inspired interface or campaign, check the following:

- [ ] The logo comes from an authorised asset and retains its proportions.
- [ ] The orange-red value is consistent and labelled as an approximation unless verified from an official brand file.
- [ ] The typography uses a deliberate display/UI hierarchy.
- [ ] Headline scale supports the message rather than overwhelming it.
- [ ] The design uses logo-derived graphics selectively.
- [ ] Product images are accurate, useful, and consistently cropped.
- [ ] Campaign imagery reflects a believable music or product context.
- [ ] Navigation, actions, and product information are easy to locate.
- [ ] Control screens prioritise frequent tasks and current state.
- [ ] Orange/white text contrast has been checked; use black for small labels on orange.
- [ ] Focus, keyboard, reduced-motion, and screen-reader states are considered.
- [ ] No unverified product specifications or brand claims have been introduced.
- [ ] Documented facts and recommended design choices remain clearly distinguishable.

**Bottom line:** build from JBL's recognisable orange-red/black/white signature, confident typography, logo-derived geometry, product clarity, and expressive music culture. Then tune the amount of energy to the medium. A campaign can be explosive; a settings screen should be composed.
