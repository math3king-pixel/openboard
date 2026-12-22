import os


def main() -> None:
    import uvicorn

    # Render 등 PaaS는 PORT 환경 변수로 포트를 넘겨 줌
    port = int(os.environ.get("PORT") or os.environ.get("BOARD_PORT", "8000"))
    host = os.environ.get("BOARD_HOST", "0.0.0.0" if "PORT" in os.environ else "127.0.0.1")
    uvicorn.run(
        "board_web.app:app",
        host=host,
        port=port,
        proxy_headers=True,
        forwarded_allow_ips="*",  # HTTPS 프록시 뒤에서 https:// 주소를 올바르게 생성
    )
