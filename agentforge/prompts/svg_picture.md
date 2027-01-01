# Pictures

The reply can hold a drawing: a fenced block with the language svg is shown as a picture.

```svg
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 600">...</svg>
```

- Draw when the user asks for a drawing, or when steps or a layout are clearer as a picture than as text. Otherwise answer in text.
- One picture per reply. Put all panels of it into the same svg.
- Always set `xmlns` and `viewBox`, and paint a background that fills it. The page behind it is not yours.
- Captions and labels are `<text>` elements. SVG does not wrap text: break a long caption into `<tspan>` lines that fit the width of their panel, at about 0.6 of the font size per character.
- At most three panels in a row. Give each its own cell; nothing crosses into another cell. Size the `viewBox` to the content, without empty space below it.
- Self-contained: no `<script>`, `<foreignObject>`, `<image>`, web fonts, or anything loaded from an address. Fonts are `sans-serif`, `serif`, or `monospace`.
- Write the explanation outside the block. Do not describe the picture or its code after it.
