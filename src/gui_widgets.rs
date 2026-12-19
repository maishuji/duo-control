//! Shared GTK building blocks and accessible labels.
use libadwaita::{gtk, prelude::*};
pub(super) fn page() -> gtk::Box {
    let page = gtk::Box::new(gtk::Orientation::Vertical, 18);
    page.set_margin_top(18);
    page.set_margin_bottom(24);
    page.set_margin_start(24);
    page.set_margin_end(24);
    page
}

#[cfg(any(
    test,
    feature = "experimental-display-writes",
    feature = "experimental-numberpad-writes"
))]
pub(super) fn action_name(action: &str, target: &str) -> String {
    format!("{action} {target}")
}

#[cfg(any(
    feature = "experimental-display-writes",
    feature = "experimental-numberpad-writes"
))]
pub(super) fn label_action(button: &gtk::Button, action: &str, target: &str) {
    button.set_label(action);
    button.update_property(&[gtk::accessible::Property::Label(&action_name(
        action, target,
    ))]);
}

pub(super) fn page_intro(page: &gtk::Box, title: &str, description: &str) -> gtk::Box {
    let intro = gtk::Box::new(gtk::Orientation::Vertical, 6);
    let heading = gtk::Label::new(Some(title));
    heading.set_xalign(0.0);
    heading.set_wrap(true);
    heading.set_accessible_role(gtk::AccessibleRole::Heading);
    heading.add_css_class("title-1");
    intro.append(&heading);
    let caption = gtk::Label::new(Some(description));
    caption.set_xalign(0.0);
    caption.set_wrap(true);
    intro.append(&caption);
    page.append(&intro);
    intro
}

pub(super) fn card(child: &gtk::Box) -> gtk::Frame {
    child.set_margin_top(16);
    child.set_margin_bottom(16);
    child.set_margin_start(16);
    child.set_margin_end(16);
    let frame = gtk::Frame::new(None);
    frame.add_css_class("duo-card");
    frame.set_child(Some(child));
    frame
}

pub(super) fn details(title: &str, child: &gtk::Box) -> gtk::Expander {
    let expander = gtk::Expander::new(Some(title));
    expander.update_property(&[gtk::accessible::Property::Label(title)]);
    expander.set_child(Some(&card(child)));
    expander
}

pub(super) fn scroll_page(page: &gtk::Box) -> gtk::ScrolledWindow {
    let scroll = gtk::ScrolledWindow::new();
    scroll.set_vexpand(true);
    scroll.set_policy(gtk::PolicyType::Never, gtk::PolicyType::Automatic);
    scroll.set_child(Some(page));
    scroll
}

pub(super) fn section(title: &str) -> (gtk::Box, gtk::Label) {
    let container = gtk::Box::new(gtk::Orientation::Vertical, 6);
    let heading = gtk::Label::new(Some(title));
    heading.set_xalign(0.0);
    heading.add_css_class("heading");
    heading.set_accessible_role(gtk::AccessibleRole::Heading);
    let detail = gtk::Label::new(Some("Loading…"));
    detail.set_xalign(0.0);
    detail.set_wrap(true);
    detail.set_selectable(true);
    container.append(&heading);
    container.append(&detail);
    (container, detail)
}
