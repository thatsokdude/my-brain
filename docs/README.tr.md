# 🧠 My Brain (Türkçe Rehber)

**AI ajanların için açık kaynaklı, yerel, bağımlılıksız ve çok dilli ikinci beyin.**

[English README](../README.md) · **Türkçe** · [فارسی](README.fa.md)

## Neler Sunar?

- **Markdown Tek Kaynak:** Tüm notların, kararların ve görevlerin kendi bilgisayarındaki Obsidian uyumlu Markdown klasöründe durur.
- **Kasa Dışı Yerel SQLite İndeksi:** İndeks kasadan ayrı tutulur; Git/iCloud/Dropbox eşitlemesi veritabanını bozmaz.
- **10 Yerleşik Dil + Türkçe Gövdeleme:** Türkçe ek soyucu (`kitabı -> kitap`, `notlar -> not`, `örneği -> örnek`), `knowledge/Glossary.md` çapraz dil sözlüğü ve `--also` çift dilli arama.
- **Doğal MCP Sunucusu (`my-brain mcp`):** Claude Desktop, Cursor, Windsurf, Antigravity ve tüm MCP istemcileriyle ek paket olmadan çalışır.
- **Çok Dilli Web Stüdyosu + Bilgi Grafiği:** `python3 brain.py web open --lang tr` ile yerel tarayıcı arayüzü, görev panosu, canlı bilgi grafiği ve hızlı yakalama.
- **0–100 Sağlık Kontrolü (`doctor`):** Kırık wikilink, sır taraması, katı görev kanıtları ve güncelleme geri alma (`rollback`).

## Hızlı Kurulum

```bash
pip install git+https://github.com/thatsokdude/my-brain.git
my-brain --vault "/tam/yol/Beynim" --lang tr install --human
```

Kurulum sonrası kontrol:
```bash
python3 brain.py doctor --human
python3 brain.py web open --lang tr
```
