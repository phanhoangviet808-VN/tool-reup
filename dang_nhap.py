"""Đăng nhập Claude Code (chỉ cần làm 1 lần trên mỗi máy)."""
import subprocess

import pipeline as P

try:
    claude = P.find_claude()
except P.UserError:
    print("""
  [!] May nay chua co Claude Code. Chon 1 trong 2 cach:
      - Cai ung dung Claude Desktop (https://claude.ai/download), mo no len, vao tab "Code" mot lan.
      - Hoac mo PowerShell va chay lenh:   irm https://claude.ai/install.ps1 | iex
      Xong thi bam dup lai file dang-nhap-claude.bat.
""")
    raise SystemExit(1)

print("Mot trang web se mo ra. Hay dang nhap bang tai khoan Claude ban dang dung (goi Pro/Max).\n")
subprocess.call([claude, "auth", "login"])
subprocess.call([claude, "auth", "status"])
print("\nXong! Ban co the dong cua so nay va mo start.bat.")
