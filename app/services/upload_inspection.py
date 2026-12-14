"""Inspect uploaded workbooks without creating a session."""
import asyncio

from app.core.parsing import inspect_excel_sheets


async def inspect_upload_sheets(filename: str, content: bytes) -> dict:
    return await asyncio.to_thread(inspect_excel_sheets, filename, content)
