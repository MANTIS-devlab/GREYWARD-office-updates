// Compiled into the app. No theme file search, background watcher or settings migration.
use std::sync::{Arc, LazyLock};

static THEME: LazyLock<Option<Arc<scheme::ThemeDef>>> = LazyLock::new(|| {
    match scheme::format::parse(include_bytes!("greyward-theme.json")) {
        Ok(file) => Some(Arc::new(file.theme)),
        Err(errors) => {
            log::error!("Could not load GREYWARD Office colours: {errors:?}");
            None
        }
    }
});

pub(super) fn apply(root: RootEnv) -> RootEnv {
    match THEME.as_ref() {
        Some(theme) => root.library_theme(Arc::clone(theme)),
        None => root,
    }
}

/// Use the same signed artwork as the launcher and the compositor.
pub(super) fn heading(ui: &mut egui::Ui, name: &'static str) {
    use widgets::contract::Show as _;
    use widgets::display::{Picture, PictureSize, Text};
    use widgets::list::ThumbSize;
    let _ = Picture::svg(name, include_bytes!("../../../greyward-branding/application.svg"))
        .extent(PictureSize::Thumb(ThumbSize::Large))
        .show(ui);
    let _ = Text::new(name).role(scheme::TypeRole::Display).show(ui);
}

#[cfg(test)]
#[test]
fn interface_theme_greyward() {
    use scheme::{Appearance, Contrast, Mode, Size, TextSize};
    let Some(theme) = THEME.as_ref() else { panic!("Invalid GREYWARD theme") };
    for mode in [Mode::Light, Mode::Dark] {
        for contrast in [Contrast::Standard, Contrast::High] {
            let appearance = Appearance {
                mode, contrast, size: Size::Comfortable, text_size: TextSize::Small, reduced_motion: true,
            };
            let resolved = scheme::resolve(theme, appearance, None);
            assert_eq!(resolved.variant_used, mode);
            assert!(resolved.warnings.is_empty(), "{:?}", resolved.warnings);
        }
    }
}
