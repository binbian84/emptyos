/* Journal — an entry's text with its Markdown links as links.
 *
 * A sibling of index.html (loaded before its inline script) so a test can run
 * it without the page's boot code. Needs esc / escAttr / EOS.sameSitePath /
 * EOS.safeHref from /static/eos.js.
 *
 * "[label](address)" becomes a link when the address is a root path on this
 * site ("/nutrition/#id") or another site written out as http(s)://. Anything
 * else stays as the characters written: an image "![…](…)", a script scheme,
 * and a relative address such as "notes.md", which from /journal/ would open
 * nothing useful. The pattern is parser.py's MARKDOWN_LINK; both must find
 * what tests/fixtures/journal_markdown_links.json lists.
 */
var JOURNAL_MARKDOWN_LINK = /(?<!!)\[([^\]\n]{1,300})\]\(((?:[^()\x00-\x20\x7f]|\([^()\x00-\x20\x7f]*\)){1,2000})\)/g;

function journalLinkHref(address) {
    return EOS.sameSitePath(address) || (/^https?:\/\//i.test(address) ? EOS.safeHref(address) : '');
}

function journalTextHtml(text) {
    var s = String(text == null ? '' : text), out = '', last = 0, m;
    while ((m = JOURNAL_MARKDOWN_LINK.exec(s))) {
        var href = journalLinkHref(m[2]);
        if (!href) continue;
        var away = /^https?:\/\//i.test(href) ? ' target="_blank" rel="noopener noreferrer"' : '';
        out += esc(s.slice(last, m.index)) + '<a href="' + escAttr(href) + '"' + away + '>' + esc(m[1]) + '</a>';
        last = m.index + m[0].length;
    }
    return out + esc(s.slice(last));
}

// One line for a snippet (search, related): each link shows as its label, as
// the Recent list's preview does (parser.entry_preview), then the cut.
function journalPlainText(text, max) {
    return String(text == null ? '' : text).replace(JOURNAL_MARKDOWN_LINK, '$1').replace(/\s+/g, ' ').slice(0, max);
}
