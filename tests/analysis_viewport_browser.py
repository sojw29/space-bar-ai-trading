"""Viewport checks shared by the dashboard and optional WebGL room."""


def resize(page, size):
    page.set_viewport_size(size)
    # WebKit can return the old body width alongside the new innerWidth.
    # Allow a layout and a ResizeObserver-driven canvas repaint, then take
    # a single sample. Never poll until overflowing content happens to fit.
    metrics = page.evaluate("""async () => {
        await new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(()=>done())))
        const root=document.documentElement
        return [innerWidth,root.clientWidth,root.scrollWidth,document.body.scrollWidth]
    }""")
    width = size["width"]
    assert metrics[:2] == [width,width] and max(metrics[2:]) <= width, (page.url,size,metrics)
