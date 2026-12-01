from tkinter import ttk


class PasswordButtons:
    """Keep a small button immediately after each visible password cell."""

    def __init__(self, tree, theme, copy, available):
        self.tree = tree
        self.px = theme.px
        self.copy = copy
        self.available = available
        self.buttons = {}
        self.timer = None
        theme.style.configure("Copy.Light.TButton", padding=(self.px(3), 0), font=theme.font(11))
        for event in ("<Map>", "<Configure>", "<B1-Motion>", "<ButtonRelease-1>"):
            tree.bind(event, self.schedule, add="+")

    def schedule(self, *_):
        if self.timer is None:
            self.timer = self.tree.after_idle(self.layout)

    def layout(self):
        self.timer = None
        if not self.tree.winfo_ismapped():
            return
        height = self.tree.winfo_height()
        width = self.tree.winfo_width()
        rows = {self.tree.identify_row(y) for y in range(0, height, self.px(45))}
        rows.add(self.tree.identify_row(max(0, height - 1)))
        rows.discard("")
        visible = set()
        for row in rows:
            box = self.tree.bbox(row, "copy")
            if not box:
                continue
            x, y, cell_width, cell_height = box
            button_width = self.px(40)
            left = x + (cell_width - button_width) // 2
            top = y + (cell_height - self.px(23)) // 2
            if left < 0 or left + button_width > width or top >= height:
                continue
            visible.add(row)
            if row not in self.buttons:
                self.buttons[row] = ttk.Button(
                    self.tree, text="复制", style="Copy.Light.TButton", takefocus=True,
                    cursor="hand2", command=lambda key=row: self.copy(key),
                )
            button = self.buttons[row]
            button.state(["!disabled" if self.available(row) else "disabled"])
            button.place(x=left, y=top, width=button_width, height=self.px(23))
        for row in self.buttons.keys() - visible:
            self.buttons.pop(row).destroy()

    def close(self):
        if self.timer is not None:
            self.tree.after_cancel(self.timer)
