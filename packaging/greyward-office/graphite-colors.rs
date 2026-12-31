// Writer, Sheets and Slides also draw parts of their interface outside the Craft shell.
// Resolve once per appearance. Keep document colours, syntax and slide themes separate.
fn resolve_colors(mode: scheme::Mode) -> Option<scheme::ColorTokens> {
    let appearance = scheme::Appearance {
        mode,
        contrast: scheme::Contrast::Standard,
        size: scheme::Size::Comfortable,
        text_size: scheme::TextSize::Small,
        reduced_motion: false,
    };
    Some(scheme::resolve(THEME.as_ref()?, appearance, None).tokens.color)
}

pub(super) fn colors(dark: bool) -> Option<&'static scheme::ColorTokens> {
    static LIGHT: LazyLock<Option<scheme::ColorTokens>> = LazyLock::new(|| resolve_colors(scheme::Mode::Light));
    static DARK: LazyLock<Option<scheme::ColorTokens>> = LazyLock::new(|| resolve_colors(scheme::Mode::Dark));
    if dark { DARK.as_ref() } else { LIGHT.as_ref() }
}

pub(super) fn ink(scheme::Rgba([r, g, b, a]): scheme::Rgba) -> egui::Color32 {
    egui::Color32::from_rgba_unmultiplied(r, g, b, a)
}
