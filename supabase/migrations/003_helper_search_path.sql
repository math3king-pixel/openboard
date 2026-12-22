-- Supabase 보안 점검(function_search_path_mutable) 대응
alter function public._board_fail(int, text) set search_path = '';
alter function public._kst(timestamptz) set search_path = '';
alter function public._like_pattern(text) set search_path = '';
