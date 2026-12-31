//! The simulated pad has a 3:2 physical aspect, independent of the window.
use duo_control::draw::{Canvas, PadBounds};
use libadwaita::gtk::{cairo, gdk};

pub(super) const BOUNDS: PadBounds = PadBounds {
    min_x: 0,
    min_y: 0,
    max_x: 1500,
    max_y: 1000,
};

#[derive(Clone, Copy, PartialEq)]
pub(super) struct Surface {
    left: f64,
    top: f64,
    width: f64,
    height: f64,
}

impl Surface {
    pub fn fit(width: i32, height: i32) -> Self {
        let (w, h) = (f64::from(width), f64::from(height));
        let scale = ((w - 20.) / 1500.).min((h - 20.) / 1000.).max(0.);
        let (width, height) = (1500. * scale, 1000. * scale);
        Self {
            left: (w - width) / 2.,
            top: (h - height) / 2.,
            width,
            height,
        }
    }

    pub fn coordinates(self, x: f64, y: f64) -> Option<(i32, i32)> {
        let x = (x - self.left) / self.width;
        let y = (y - self.top) / self.height;
        if !(0.0..=1.0).contains(&x) || !(0.0..=1.0).contains(&y) {
            return None;
        }
        Some(((x * 1500.).round() as i32, (y * 1000.).round() as i32))
    }

    pub fn paint(
        self,
        cr: &cairo::Context,
        canvas: &Canvas,
        color: gdk::RGBA,
        guide: bool,
        ink: f64,
    ) -> Result<(), cairo::Error> {
        let Self {
            left,
            top,
            width,
            height,
        } = self;
        cr.translate(left, top);
        let tint = |alpha| {
            cr.set_source_rgba(
                color.red().into(),
                color.green().into(),
                color.blue().into(),
                alpha,
            )
        };
        tint(0.75);
        cr.set_line_width(1.5);
        cr.rectangle(0., 0., width, height);
        cr.stroke()?;
        if guide {
            tint(0.36);
            cr.set_line_width(1.);
            cr.set_dash(&[5., 5.], 0.);
            let start = (width - height) / 2.;
            for x in [start, width / 2., start + height] {
                cr.move_to(x, 0.);
                cr.line_to(x, height);
            }
            cr.move_to(start, height / 2.);
            cr.line_to(start + height, height / 2.);
            cr.stroke()?;
            cr.set_dash(&[], 0.);
        }
        tint(1.);
        cr.set_line_cap(cairo::LineCap::Round);
        cr.set_line_join(cairo::LineJoin::Round);
        cr.set_line_width(ink);
        for stroke in canvas.completed().iter().chain(canvas.active()) {
            if let Some((first, rest)) = stroke.0.split_first() {
                let (x, y) = (first.x * width, first.y * height);
                if rest.is_empty() {
                    cr.arc(x, y, ink / 2., 0., std::f64::consts::TAU);
                    cr.fill()?;
                } else {
                    cr.move_to(x, y);
                    for point in rest {
                        cr.line_to(point.x * width, point.y * height);
                    }
                    cr.stroke()?;
                }
            }
        }
        if let Some(last) = canvas.active().and_then(|s| s.0.last()) {
            cr.set_line_width(1.5);
            cr.arc(
                last.x * width,
                last.y * height,
                ink / 2. + 5.,
                0.,
                std::f64::consts::TAU,
            );
            cr.stroke()?;
        }
        Ok(())
    }
}

#[test]
fn fitted_surface_preserves_aspect_and_excludes_margins() {
    for (w, h) in [(640, 320), (320, 640), (500, 340)] {
        let s = Surface::fit(w, h);
        assert!((s.width / s.height - 1.5).abs() < 0.001);
        assert_eq!(s.coordinates(s.left, s.top), Some((0, 0)));
        assert_eq!(
            s.coordinates(w as f64 / 2., h as f64 / 2.),
            Some((750, 500))
        );
        assert_eq!(s.coordinates(s.left - 0.01, s.top), None);
        assert_eq!(s.coordinates(s.left, s.top + s.height + 0.01), None);
    }
    assert_eq!(Surface::fit(10, 10).coordinates(5., 5.), None);
}
