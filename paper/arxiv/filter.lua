-- Pandoc filter for the Typst -> LaTeX arXiv conversion (used by convert.py).
-- Pass 1: pandoc's typst reader emits a `<label>` as an empty Span in its own
-- paragraph right after the labelled heading/figure/table. Attach it to that
-- element and remember its kind.
-- Pass 2: turn label references into "Figure~\ref{..}" etc. (as Typst prints
-- them), citations into \cite{..}, and clean up links, images and math.

local kinds = {}

local function lone_label(b)
  if b.t == 'Para' and #b.content == 1 and b.content[1].t == 'Span'
     and #b.content[1].content == 0 and b.content[1].identifier ~= '' then
    return b.content[1].identifier
  end
end

local function attach(blocks)
  local out = pandoc.Blocks({})
  for _, b in ipairs(blocks) do
    local id = lone_label(b)
    local prev = out[#out]
    if id and prev then
      if prev.t == 'Header' then
        prev.identifier = id; kinds[id] = 'Section'
      elseif prev.t == 'Figure' then
        -- a figure whose only content is a table is a table in Typst
        local inner = prev.content[1]
        if #prev.content == 1 and inner.t == 'Table' then
          inner.identifier = id
          inner.caption = prev.caption
          out[#out] = inner
          kinds[id] = 'Table'
        else
          prev.identifier = id; kinds[id] = 'Figure'
        end
      elseif prev.t == 'Table' then
        prev.identifier = id; kinds[id] = 'Table'
      else
        out:insert(b) -- unknown target: keep the anchor
      end
    elseif id and not prev then
      out:insert(b)
    else
      out:insert(b)
    end
  end
  return out
end

local function ref(id)
  local k = kinds[id]
  if not k then
    io.stderr:write('WARNING: reference to unknown label ' .. id .. '\n')
    return pandoc.RawInline('latex', '\\ref{' .. id .. '}')
  end
  return pandoc.RawInline('latex', k .. '~\\ref{' .. id .. '}')
end

local pass2 = {
  Str = function(s)
    -- pandoc writes ^ as \^{} (an accent); Typst prints a literal caret
    if s.text:find('^', 1, true) then
      local out, first = {}, true
      for part in (s.text .. '^'):gmatch('([^^]*)%^') do
        if not first then table.insert(out, pandoc.RawInline('latex', '\\textasciicircum{}')) end
        if part ~= '' then table.insert(out, pandoc.Str(part)) end
        first = false
      end
      return out
    end
  end,
  Link = function(l)
    local id = l.target:match('^#(.+)$')
    if id then return ref(id) end
    -- bare URLs swallow trailing punctuation ("…/graphtory,")
    local url, p = l.target:match('^(.-)([%.,;:]+)$')
    if url and l.target:match('^https?://') then
      local text = pandoc.utils.stringify(l.content)
      local content = l.content
      if text == l.target then content = { pandoc.Str(url) } end
      return { pandoc.Link(content, url), pandoc.Str(p) }
    end
  end,
  Cite = function(c)
    local keys, out = {}, {}
    for _, ci in ipairs(c.citations) do
      if kinds[ci.id] then
        if #keys > 0 then
          table.insert(out, pandoc.RawInline('latex', '\\cite{' .. table.concat(keys, ',') .. '}'))
          keys = {}
        end
        table.insert(out, ref(ci.id))
      else
        table.insert(keys, ci.id)
      end
    end
    if #keys > 0 then
      table.insert(out, pandoc.RawInline('latex', '\\cite{' .. table.concat(keys, ',') .. '}'))
    end
    return out
  end,
  Image = function(img)
    -- arXiv needs relative paths
    img.src = 'figures/' .. img.src:match('([^/]+)$')
    return img
  end,
  Math = function(m)
    local t = m.text:gsub('\\mathrm{([^}]*%-[^}]*)}', '\\text{%1}')
    -- the typst reader drops \text for a quoted string used as a function head
    t = (' ' .. t):gsub('([^\\%a{])(%a[%w]*%-[%w%-]+)', '%1\\text{%2}'):sub(2)
    m.text = t
    return m
  end,
}

return {
  { Blocks = attach },
  pass2,
}
