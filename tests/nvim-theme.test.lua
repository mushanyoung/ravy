-- Exercise the rendered plugin callbacks without downloading a plugin manager or theme.
local fixture = assert(vim.env.RAVY_NVIM_THEME_FIXTURE)
local plugins = {}
package.loaded.lazy = {
  setup = function(specs, opts)
    assert(vim.deep_equal(opts.install.colorscheme, { "windflower", "default" }))
    for _, spec in ipairs(specs) do
      if spec[1] then
        plugins[spec[1]] = spec
      end
    end
  end,
}
require("ravy.plugins").setup()

local theme = assert(plugins["mushanyoung/vim-windflower"])
vim.fn.writefile({
  "let g:colors_name = 'windflower'",
  "highlight PmenuSel guifg=#000000 guibg=#87af5f gui=reverse",
}, fixture)
theme.config()
assert(vim.g.colors_name == "windflower")
local selection = vim.api.nvim_get_hl(0, { name = "PmenuSel" })
assert(not selection.reverse and selection.bg == 0x87af5f, "keep the theme's selection background")

local statusline
package.loaded.lualine = {
  setup = function(opts)
    statusline = opts.options.theme
  end,
}
plugins["nvim-lualine/lualine.nvim"].config()
assert(statusline == "auto", "lualine should follow the active colorscheme")

vim.cmd.colorscheme("evening")
theme.config()
assert(vim.g.colors_name == "evening", "preserve an explicitly selected theme")
