//! Window-local styling and non-hardware preferences.
#[cfg(feature = "experimental-numberpad-writes")]
use libadwaita::glib;
use libadwaita::{self as adw, gtk, prelude::*};
#[cfg(feature = "experimental-numberpad-writes")]
use std::{cell::Cell, io, rc::Rc};
const CHERRY_ACCENT: ([u8; 3], [u8; 3]) = ([255, 157, 183], [40, 16, 26]);

#[cfg(feature = "experimental-numberpad-writes")]
fn preferences_path() -> std::path::PathBuf {
    glib::user_config_dir().join("duo-control/preferences.json")
}

#[cfg(all(test, feature = "experimental-numberpad-writes"))]
fn preferences(text: &str) -> (u32, i32, i32, u32) {
    let data = serde_json::from_str(text).unwrap_or_default();
    window_preferences(&data)
}

#[cfg(feature = "experimental-numberpad-writes")]
fn window_preferences(data: &serde_json::Value) -> (u32, i32, i32, u32) {
    let theme = match data["theme"].as_str() {
        Some("dark") => 1,
        Some("cherry") => 2,
        _ => 0,
    };
    let size = |key: &str, fallback| {
        if data["remember_size"] == false {
            return fallback;
        }
        data[key]
            .as_i64()
            .filter(|v| (320..=8192).contains(v))
            .map_or(fallback, |v| v as i32)
    };
    let saved = data["keyboard_restore"]
        .as_u64()
        .and_then(|value| u32::try_from(value).ok())
        .unwrap_or_default();
    (
        theme,
        size("width", 900),
        size("height", 720),
        remember_keyboard_level(2, saved),
    )
}

#[cfg(any(
    feature = "experimental-writes",
    feature = "experimental-numberpad-writes"
))]
pub(super) fn remember_keyboard_level(previous: u32, observed: u32) -> u32 {
    match observed {
        1..=3 => observed,
        _ => previous,
    }
}

#[cfg(all(test, feature = "experimental-numberpad-writes"))]
#[test]
fn invalid_preferences_fall_back_without_applying_device_state() {
    assert_eq!(preferences("not json"), (0, 900, 720, 2));
    assert_eq!(
        preferences(r#"{"theme":"cherry","width":1024,"height":-1}"#),
        (2, 1024, 720, 2)
    );
}

#[cfg(all(test, feature = "experimental-numberpad-writes"))]
#[test]
fn keyboard_restore_level_survives_off_and_rejects_bad_preferences() {
    for value in ["0", "4", "-1", "null"] {
        let data = format!(r#"{{"keyboard_restore":{value}}}"#);
        assert_eq!(preferences(&data).3, 2);
    }
    assert_eq!(preferences(r#"{"keyboard_restore":1}"#).3, 1);
    assert_eq!(remember_keyboard_level(3, 0), 3);
    assert_eq!(remember_keyboard_level(1, 2), 2);
}

#[cfg(all(test, feature = "experimental-numberpad-writes"))]
#[test]
fn settings_restore_only_known_pages_and_text_sizes() {
    let saved = serde_json::json!({"start_page": "NumberPad", "text_size": 125});
    assert_eq!(settings_indices(&saved), (3, 3));
    for (index, percent) in [75, 90, 100, 125, 150].into_iter().enumerate() {
        let saved = serde_json::json!({"text_size": percent});
        assert_eq!(settings_indices(&saved).1, index as u32);
    }
    let disabled = r#"{"remember_size":false,"width":1200,"height":980,"theme":"dark"}"#;
    assert_eq!(preferences(disabled), (1, 900, 720, 2));
    let unknown = serde_json::json!({"start_page": "missing", "text_size": 999});
    assert_eq!(settings_indices(&unknown), (0, 2));
    assert_eq!(settings_indices(&serde_json::Value::Null), (0, 2));
}

#[cfg(feature = "desktop-alpha")]
pub(super) const START_PAGES: [&str; 5] = [
    "Overview",
    "Keyboard",
    "Lower screen",
    "NumberPad",
    "Drawing",
];
#[cfg(all(
    feature = "experimental-numberpad-writes",
    not(feature = "desktop-alpha")
))]
pub(super) const START_PAGES: [&str; 4] = ["Overview", "Keyboard", "Lower screen", "NumberPad"];

#[cfg(feature = "experimental-numberpad-writes")]
const TEXT_SIZES: [u64; 5] = [75, 90, 100, 125, 150];

#[cfg(feature = "experimental-numberpad-writes")]
fn settings_indices(data: &serde_json::Value) -> (u32, u32) {
    let start = START_PAGES
        .iter()
        .position(|page| data["start_page"] == *page);
    let size = TEXT_SIZES
        .iter()
        .position(|size| data["text_size"] == *size);
    (start.unwrap_or_default() as u32, size.unwrap_or(2) as u32)
}

#[cfg(feature = "experimental-numberpad-writes")]
fn setting(group: &adw::PreferencesGroup, title: &str, control: &impl IsA<gtk::Widget>) {
    let row = adw::ActionRow::builder().title(title).build();
    if let Some(hint) = control.tooltip_text() {
        row.set_tooltip_text(Some(&hint));
    }
    control.set_valign(gtk::Align::Center);
    control
        .as_ref()
        .update_property(&[gtk::accessible::Property::Label(title)]);
    row.add_suffix(control);
    row.set_activatable_widget(Some(control));
    group.add(&row);
}

pub(super) fn theme_selector(window: &adw::ApplicationWindow) -> gtk::DropDown {
    let selector = gtk::DropDown::from_strings(&["System", "Dark", "Cherry"]);
    selector.set_tooltip_text(Some("Color theme"));
    selector.update_property(&[gtk::accessible::Property::Label("Color theme")]);
    let provider = gtk::CssProvider::new();
    let ([r, g, b], [fr, fg, fb]) = CHERRY_ACCENT;
    provider.load_from_data(&format!(
        "window.duo-smallest {{ font-size: 75%; }}
         window.duo-small {{ font-size: 90%; }}
         window.duo-large {{ font-size: 125%; }}
         window.duo-largest {{ font-size: 150%; }}
         window.duo-focus :focus-visible {{ outline: 3px solid currentColor; outline-offset: -3px; }}
         scale.brightness {{ padding: 10px 12px; }}
         scale.brightness trough, scale.brightness highlight {{ min-height: 8px; border-radius: 8px; }}
         scale.brightness slider {{ min-width: 20px; min-height: 20px; margin: -7px; border-radius: 50%; }}
         scale.brightness value {{ font-weight: bold; }}
         scale.brightness:focus-visible trough {{ outline: 2px solid currentColor; outline-offset: 5px; }}
         .duo-cherry scale.brightness:not(:disabled) highlight {{ background: #ff9db7; }}
         .duo-cherry scale.brightness:not(:disabled) slider {{ background: #fff1f6; border: 2px solid #b23a66; }}
         .duo-cherry {{ background-color: #29131f; }} \
         .duo-cherry headerbar {{ background-color: #4a2035; color: #fff1f6; }} \
         .duo-cherry notebook > stack {{ background-color: #29131f; }} \
         .duo-cherry .duo-card {{ background-color: #3b1b2c; border-color: #ab637e; }} \
         .duo-cherry .title-1, .duo-cherry .title-2, .duo-cherry .title-3 {{ color: #ffbdd0; }} \
         .duo-cherry button.duo-primary:not(:disabled) {{ \
         background: rgb({r}, {g}, {b}); color: rgb({fr}, {fg}, {fb}); }} \
         .duo-cherry button.duo-primary:not(:disabled):focus-visible {{ \
         outline: 2px solid currentColor; outline-offset: -4px; }}"
    ));
    let display = gtk::prelude::WidgetExt::display(window);
    gtk::style_context_add_provider_for_display(
        &display,
        &provider,
        gtk::STYLE_PROVIDER_PRIORITY_APPLICATION,
    );
    let manager = adw::StyleManager::default();
    let selected_manager = manager.clone();
    let weak_window = window.downgrade();
    selector.connect_selected_notify(move |selector| {
        let Some(window) = weak_window.upgrade() else {
            return;
        };
        let choice = selector.selected();
        selected_manager.set_color_scheme(if matches!(choice, 1 | 2) {
            adw::ColorScheme::ForceDark
        } else {
            adw::ColorScheme::Default
        });
        if choice == 2 && !selected_manager.is_high_contrast() {
            window.add_css_class("duo-cherry");
        } else {
            window.remove_css_class("duo-cherry");
        }
    });
    let weak_window = window.downgrade();
    let weak_selector = selector.downgrade();
    let contrast_handler = manager.connect_high_contrast_notify(move |manager| {
        if let (Some(window), Some(selector)) = (weak_window.upgrade(), weak_selector.upgrade()) {
            if selector.selected() == 2 && !manager.is_high_contrast() {
                window.add_css_class("duo-cherry");
            } else {
                window.remove_css_class("duo-cherry");
            }
        }
    });
    let contrast_handler = std::cell::Cell::new(Some(contrast_handler));
    window.connect_destroy(move |_| {
        if let Some(handler) = contrast_handler.take() {
            manager.disconnect(handler);
        }
        gtk::style_context_remove_provider_for_display(&display, &provider);
        manager.set_color_scheme(adw::ColorScheme::Default);
    });
    selector
}

#[cfg(test)]
#[test]
fn cherry_accent_text_meets_normal_text_contrast() {
    fn luminance(rgb: [u8; 3]) -> f64 {
        let [r, g, b] = rgb.map(|channel| {
            let value = f64::from(channel) / 255.0;
            if value <= 0.04045 {
                value / 12.92
            } else {
                ((value + 0.055) / 1.055).powf(2.4)
            }
        });
        0.2126 * r + 0.7152 * g + 0.0722 * b
    }
    let (background, foreground) = CHERRY_ACCENT;
    assert!((luminance(background) + 0.05) / (luminance(foreground) + 0.05) >= 4.5);
}

#[cfg(feature = "experimental-numberpad-writes")]
pub(super) fn attach(
    window: &adw::ApplicationWindow,
    settings: &gtk::Box,
    sidebar: &gtk::ListBox,
    keyboard_restore: &Rc<Cell<u32>>,
    theme: gtk::DropDown,
) {
    let path = preferences_path();
    let saved = std::fs::read_to_string(&path).unwrap_or_default();
    let data = serde_json::from_str(&saved).unwrap_or_default();
    let (choice, width, height, saved_level) = window_preferences(&data);
    let (start, size) = settings_indices(&data);
    sidebar.select_row(sidebar.row_at_index(start as i32).as_ref());

    let appearance = adw::PreferencesGroup::builder().title("Appearance").build();
    setting(&appearance, "Color theme", &theme);
    settings.append(&appearance);

    let startup = adw::PreferencesGroup::builder().title("Startup").build();
    let page_choice = gtk::DropDown::from_strings(&START_PAGES);
    page_choice.set_selected(start);
    let remember = gtk::Switch::new();
    remember.set_active(data["remember_size"].as_bool().unwrap_or(true));
    setting(&startup, "Open on", &page_choice);
    setting(&startup, "Remember window size", &remember);
    settings.append(&startup);

    let accessibility = adw::PreferencesGroup::builder()
        .title("Accessibility")
        .build();
    let sizes = TEXT_SIZES.map(|size| format!("{size}%"));
    let text = gtk::DropDown::from_strings(&sizes.each_ref().map(String::as_str));
    text.set_selected(2);
    let weak = window.downgrade();
    text.connect_selected_notify(move |selector| {
        if let Some(window) = weak.upgrade() {
            window.remove_css_class("duo-smallest");
            window.remove_css_class("duo-small");
            window.remove_css_class("duo-large");
            window.remove_css_class("duo-largest");
            match selector.selected() {
                0 => window.add_css_class("duo-smallest"),
                1 => window.add_css_class("duo-small"),
                3 => window.add_css_class("duo-large"),
                4 => window.add_css_class("duo-largest"),
                _ => (),
            }
        }
    });
    text.set_selected(size);
    let focus = gtk::Switch::new();
    focus.set_tooltip_text(Some(
    "When you press Tab or Shift+Tab, a thicker outline shows which control will receive your next key press.",
));
    let weak = window.downgrade();
    focus.connect_active_notify(move |toggle| {
        if let Some(window) = weak.upgrade() {
            if toggle.is_active() {
                window.add_css_class("duo-focus");
            } else {
                window.remove_css_class("duo-focus");
            }
        }
    });
    focus.set_active(data["strong_focus"].as_bool().unwrap_or(false));
    setting(&accessibility, "Text size", &text);
    setting(&accessibility, "Stronger keyboard focus", &focus);
    settings.append(&accessibility);
    keyboard_restore.set(saved_level);
    let saved_restore = keyboard_restore.clone();
    window.set_default_size(width, height);
    theme.set_selected(choice);
    window.connect_close_request(move |window| {
        let (width, height) = window.default_size();
        let choice = match theme.selected() {
            1 => "dark",
            2 => "cherry",
            _ => "system",
        };
        let mut data = serde_json::json!({
            "theme": choice, "keyboard_restore": saved_restore.get(),
            "start_page": START_PAGES.get(page_choice.selected() as usize),
            "text_size": TEXT_SIZES.get(text.selected() as usize),
            "strong_focus": focus.is_active(), "remember_size": remember.is_active(),
        });
        if remember.is_active() {
            data["width"] = width.into();
            data["height"] = height.into();
        }
        if let Some(parent) = path.parent() {
            let saved = std::fs::create_dir_all(parent).and_then(|()| {
                gtk::gio::File::for_path(&path)
                    .replace_contents(
                        data.to_string().as_bytes(),
                        None,
                        false,
                        gtk::gio::FileCreateFlags::PRIVATE
                            | gtk::gio::FileCreateFlags::REPLACE_DESTINATION,
                        gtk::gio::Cancellable::NONE,
                    )
                    .map_err(io::Error::other)
            });
            if let Err(error) = saved {
                eprintln!("Could not save preferences: {error}");
            }
        }
        glib::Propagation::Proceed
    });
}
