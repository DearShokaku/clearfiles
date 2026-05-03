#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
重复文件清理工具
通过比对文件的MD5哈希值找出所有内容完全相同的重复文件，
按大小排序输出终端报表，并提供批量移动重复文件到回收站的交互式选项。
"""

import argparse
import hashlib
import os
import sys
from pathlib import Path
from collections import defaultdict

try:
    from send2trash import send2trash
    HAS_SEND2TRASH = True
except ImportError:
    HAS_SEND2TRASH = False
    print("警告: 未安装 send2trash 库，将使用永久删除模式")
    print("建议安装: pip install send2trash")

# 常量定义
PARTIAL_HASH_SIZE = 1024 * 1024  # 1MB，用于快速筛选的局部哈希大小


def get_file_identifiers(file_path: Path) -> tuple:
    """
    获取文件的唯一标识符，用于检测硬链接
    
    Args:
        file_path: 文件路径
    
    Returns:
        (device, inode) 元组，用于唯一标识文件
    """
    try:
        stat_info = file_path.stat()
        return (stat_info.st_dev, stat_info.st_ino)
    except (IOError, PermissionError, OSError):
        return (None, None)


def get_partial_hash(file_path: Path, partial_size: int = PARTIAL_HASH_SIZE) -> str:
    """
    计算文件头部的局部哈希值，用于快速筛选
    
    Args:
        file_path: 文件路径
        partial_size: 读取的字节数，默认1MB
    
    Returns:
        文件头部的MD5哈希值字符串
    """
    md5 = hashlib.md5()
    try:
        with open(file_path, 'rb') as f:
            data = f.read(partial_size)
            md5.update(data)
        return md5.hexdigest()
    except (IOError, PermissionError, OSError) as e:
        print(f"警告: 无法读取文件 {file_path}: {e}")
        return None


def get_full_hash(file_path: Path, block_size: int = 65536) -> str:
    """
    计算文件的完整MD5哈希值，支持大文件分块读取
    
    Args:
        file_path: 文件路径
        block_size: 分块大小，默认64KB
    
    Returns:
        文件的完整MD5哈希值字符串
    """
    md5 = hashlib.md5()
    try:
        with open(file_path, 'rb') as f:
            while True:
                data = f.read(block_size)
                if not data:
                    break
                md5.update(data)
        return md5.hexdigest()
    except (IOError, PermissionError, OSError) as e:
        print(f"警告: 无法读取文件 {file_path}: {e}")
        return None


def find_duplicate_files(directory: Path, ignore_hard_links: bool = True) -> dict:
    """
    查找指定目录下的所有重复文件，使用优化的多级筛选算法
    
    算法优化：
    1. 按文件大小分组（相同大小才可能重复）
    2. 对相同大小的文件计算头部1MB局部哈希（快速筛选）
       - 对于 <=1MB 的小文件：局部哈希就是全量哈希，直接归入最终结果
       - 对于 >1MB 的大文件：需要进一步计算完整哈希
    3. 对局部哈希相同的大文件计算完整MD5哈希（精确比对）
    4. 可选：忽略硬链接（同一文件的多个链接）
    
    Args:
        directory: 目标目录路径
        ignore_hard_links: 是否忽略硬链接，默认True
    
    Returns:
        字典，键为MD5哈希值，值为相同哈希值的文件路径列表
    """
    print(f"正在扫描目录: {directory}")
    
    # 第一步：按文件大小分组，相同大小的文件才可能重复
    size_to_files = defaultdict(list)
    total_files = 0
    skipped_files = 0
    
    # 用于跟踪已处理的文件标识符，检测硬链接
    processed_identifiers = set()
    
    for root, dirs, files in os.walk(directory):
        dirs[:] = [d for d in dirs if not d.startswith('.')]  # 跳过隐藏目录
        for file_name in files:
            if file_name.startswith('.'):  # 跳过隐藏文件
                skipped_files += 1
                continue
            
            file_path = Path(root) / file_name
            try:
                # 检测硬链接
                file_identifier = get_file_identifiers(file_path)
                if ignore_hard_links and file_identifier in processed_identifiers:
                    skipped_files += 1
                    continue
                
                if file_identifier != (None, None):
                    processed_identifiers.add(file_identifier)
                
                file_size = file_path.stat().st_size
                size_to_files[file_size].append(file_path)
                total_files += 1
            except (IOError, PermissionError, OSError):
                skipped_files += 1
                continue
    
    print(f"总共扫描了 {total_files} 个文件，跳过了 {skipped_files} 个文件")
    if ignore_hard_links:
        print(f"已启用硬链接忽略功能")
    
    # 第二步：对相同大小的文件计算头部1MB局部哈希（快速筛选）
    print(f"正在进行第一阶段筛选（计算头部1MB局部哈希）...")
    
    # 统计需要处理的候选文件数量
    partial_candidate_count = sum(len(files) for size, files in size_to_files.items() if len(files) > 1)
    partial_processed_count = 0
    
    # 按 (大小, 局部哈希) 分组 - 仅用于 >1MB 的大文件
    size_partial_to_files = defaultdict(list)
    
    # 直接按完整哈希分组 - 用于 <=1MB 的小文件（局部哈希就是全量哈希）
    hash_to_files = defaultdict(list)
    
    # 统计小文件数量，用于优化效果展示
    small_file_count = 0
    large_file_count = 0
    
    for size, files in size_to_files.items():
        if len(files) <= 1:
            continue
        
        # 判断文件大小是否 <=1MB
        is_small_file = size <= PARTIAL_HASH_SIZE
        
        for file_path in files:
            partial_processed_count += 1
            if partial_processed_count % 10 == 0 or partial_processed_count == partial_candidate_count:
                print(f"\r正在计算局部哈希: {partial_processed_count}/{partial_candidate_count}", end="")
                sys.stdout.flush()
            
            partial_hash = get_partial_hash(file_path)
            if partial_hash:
                if is_small_file:
                    # 对于 <=1MB 的小文件，局部哈希就是全量哈希，直接归入最终结果
                    hash_to_files[partial_hash].append(file_path)
                    small_file_count += 1
                else:
                    # 对于 >1MB 的大文件，需要进一步计算完整哈希
                    key = (size, partial_hash)
                    size_partial_to_files[key].append(file_path)
                    large_file_count += 1
    
    print("\n第一阶段筛选完成")
    
    # 第三步：对局部哈希相同的大文件计算完整MD5哈希（精确比对）
    # 只有 >1MB 且局部哈希相同的文件才需要进入这一步
    
    # 统计需要处理的大文件候选数量
    large_file_candidate_count = sum(len(files) for key, files in size_partial_to_files.items() if len(files) > 1)
    
    if large_file_candidate_count > 0:
        print(f"正在进行第二阶段筛选（计算大文件完整MD5哈希）...")
        print(f"  小文件 (<=1MB): {small_file_count} 个，已直接使用局部哈希作为完整哈希")
        print(f"  大文件 (>1MB): {large_file_candidate_count} 个，需要计算完整哈希")
        
        full_processed_count = 0
        
        for key, files in size_partial_to_files.items():
            if len(files) <= 1:
                continue
            
            for file_path in files:
                full_processed_count += 1
                if full_processed_count % 10 == 0 or full_processed_count == large_file_candidate_count:
                    print(f"\r正在计算完整哈希: {full_processed_count}/{large_file_candidate_count}", end="")
                    sys.stdout.flush()
                
                full_hash = get_full_hash(file_path)
                if full_hash:
                    hash_to_files[full_hash].append(file_path)
        
        print("\n第二阶段筛选完成")
    else:
        print(f"  小文件 (<=1MB): {small_file_count} 个，已直接使用局部哈希作为完整哈希")
        print(f"  大文件 (>1MB): 0 个，无需计算完整哈希")
        print("第二阶段筛选跳过（无大文件需要处理）")
    
    # 第四步：筛选出真正有重复的文件
    duplicates = {h: files for h, files in hash_to_files.items() if len(files) > 1}
    
    # 统计优化效果
    if partial_candidate_count > 0:
        # 计算减少的完整哈希计算量
        # 原来的完整哈希计算量 = partial_candidate_count（所有候选文件都要计算完整哈希）
        # 现在的完整哈希计算量 = large_file_candidate_count（只有大文件候选需要计算）
        # 但还要考虑：小文件候选中，局部哈希不同的不会被计入 large_file_candidate_count
        # 实际上，小文件的完整哈希计算被完全跳过了（直接使用局部哈希）
        
        # 更准确的优化效果计算：
        # 1. 小文件：所有小文件候选都跳过了完整哈希计算
        # 2. 大文件：只有局部哈希相同的大文件候选才需要计算完整哈希
        
        # 计算理论上需要计算完整哈希的数量（旧算法）
        old_full_count = partial_candidate_count
        
        # 计算实际需要计算完整哈希的数量（新算法）
        new_full_count = large_file_candidate_count
        
        reduction = 100 - (new_full_count / old_full_count * 100) if old_full_count > 0 else 0
        print(f"优化效果: 完整哈希计算量减少了 {reduction:.1f}%")
        print(f"  - 小文件 (<=1MB): 跳过了 {small_file_count} 次完整哈希计算")
        if large_file_count > 0:
            print(f"  - 大文件 (>1MB): 局部哈希筛选减少了 {large_file_count - large_file_candidate_count} 次完整哈希计算")
    
    return duplicates


def format_file_size(size: int) -> str:
    """
    格式化文件大小为人类可读的格式
    
    Args:
        size: 文件大小（字节）
    
    Returns:
        格式化后的文件大小字符串
    """
    for unit in ['B', 'KB', 'MB', 'GB', 'TB']:
        if size < 1024:
            return f"{size:.2f} {unit}"
        size /= 1024
    return f"{size:.2f} PB"


def generate_report(duplicates: dict) -> list:
    """
    生成重复文件报表，按总大小从大到小排序
    
    Args:
        duplicates: 重复文件字典
    
    Returns:
        排序后的重复文件列表
    """
    if not duplicates:
        return []
    
    # 计算每个重复组的统计信息
    duplicate_groups = []
    for file_hash, files in duplicates.items():
        # 获取文件大小（所有文件大小相同）
        file_size = files[0].stat().st_size
        # 总浪费空间 = (文件数量 - 1) * 文件大小
        wasted_space = (len(files) - 1) * file_size
        
        duplicate_groups.append({
            'hash': file_hash,
            'files': files,
            'file_size': file_size,
            'file_count': len(files),
            'wasted_space': wasted_space
        })
    
    # 按总浪费空间从大到小排序
    duplicate_groups.sort(key=lambda x: x['wasted_space'], reverse=True)
    
    return duplicate_groups


def display_report(duplicate_groups: list):
    """
    在终端显示重复文件报表
    
    Args:
        duplicate_groups: 排序后的重复文件列表
    """
    if not duplicate_groups:
        print("\n" + "=" * 60)
        print("恭喜！未找到任何重复文件。")
        print("=" * 60)
        return
    
    total_duplicates = sum(group['file_count'] - 1 for group in duplicate_groups)
    total_wasted = sum(group['wasted_space'] for group in duplicate_groups)
    
    print("\n" + "=" * 80)
    print(f"发现 {total_duplicates} 个重复文件，共占用 {format_file_size(total_wasted)} 空间")
    print("=" * 80)
    
    for i, group in enumerate(duplicate_groups, 1):
        print(f"\n【第 {i} 组】")
        print(f"  文件大小: {format_file_size(group['file_size'])}")
        print(f"  重复数量: {group['file_count']} 个")
        print(f"  浪费空间: {format_file_size(group['wasted_space'])}")
        print(f"  以下是相同文件:")
        
        for j, file_path in enumerate(group['files'], 1):
            print(f"    [{j}] {file_path}")
    
    print("\n" + "=" * 80)


def interactive_cleanup(duplicate_groups: list):
    """
    交互式清理重复文件
    
    Args:
        duplicate_groups: 排序后的重复文件列表
    """
    if not duplicate_groups:
        return
    
    print("\n" + "=" * 80)
    print("重复文件清理模式")
    print("=" * 80)
    print("\n操作说明:")
    print("  1. 对于每个重复组，您可以选择保留哪个文件，删除其他文件")
    print("  2. 输入数字选择要保留的文件（其他将被移动到回收站）")
    print("  3. 输入 's' 跳过当前组")
    print("  4. 输入 'q' 退出清理模式")
    print("  5. 输入 'all' 自动保留每组的第一个文件，删除其他所有")
    
    if not HAS_SEND2TRASH:
        print("\n警告: 由于未安装 send2trash，删除的文件将无法恢复！")
    
    # 修复Bug：正确处理 'all' 选项
    print("\n请选择操作模式:")
    print("  - 输入 'y' 进入交互式清理模式")
    print("  - 输入 'all' 自动保留每组第一个文件，批量删除其他")
    print("  - 输入 'n' 取消清理")
    response = input("请输入选择: ").strip().lower()
    
    if response == 'all':
        # 自动清理模式：保留每组的第一个文件
        print("\n开始自动清理（保留每组第一个文件）...")
        deleted_count = 0
        deleted_size = 0
        
        for group in duplicate_groups:
            # 保留第一个文件，删除其他文件
            for file_path in group['files'][1:]:
                try:
                    if HAS_SEND2TRASH:
                        send2trash(str(file_path))
                    else:
                        file_path.unlink()
                    
                    deleted_count += 1
                    deleted_size += group['file_size']
                    print(f"  已删除: {file_path}")
                except Exception as e:
                    print(f"  删除失败 {file_path}: {e}")
        
        print(f"\n清理完成！共删除 {deleted_count} 个文件，释放 {format_file_size(deleted_size)} 空间")
        return
    
    if response != 'y':
        print("已取消清理。")
        return
    
    # 交互式清理模式
    deleted_count = 0
    deleted_size = 0
    
    for i, group in enumerate(duplicate_groups, 1):
        print(f"\n{'=' * 80}")
        print(f"【第 {i} 组 / 共 {len(duplicate_groups)} 组】")
        print(f"  文件大小: {format_file_size(group['file_size'])}")
        print(f"  重复数量: {group['file_count']} 个")
        print(f"  浪费空间: {format_file_size(group['wasted_space'])}")
        print(f"\n  请选择要保留的文件（输入数字）:")
        
        for j, file_path in enumerate(group['files'], 1):
            print(f"    [{j}] {file_path}")
        
        print(f"    [s] 跳过此组")
        print(f"    [q] 退出清理")
        
        while True:
            choice = input("\n请输入选择: ").strip().lower()
            
            if choice == 'q':
                print("已退出清理模式。")
                print(f"\n清理完成！共删除 {deleted_count} 个文件，释放 {format_file_size(deleted_size)} 空间")
                return
            
            if choice == 's':
                print("已跳过此组。")
                break
            
            try:
                keep_index = int(choice)
                if 1 <= keep_index <= len(group['files']):
                    # 确认删除
                    keep_file = group['files'][keep_index - 1]
                    delete_files = [f for f in group['files'] if f != keep_file]
                    
                    print(f"\n  保留文件: {keep_file}")
                    print(f"  将删除以下 {len(delete_files)} 个文件:")
                    for f in delete_files:
                        print(f"    - {f}")
                    
                    confirm = input("  确认删除？(y/n): ").strip().lower()
                    if confirm == 'y':
                        for file_path in delete_files:
                            try:
                                if HAS_SEND2TRASH:
                                    send2trash(str(file_path))
                                else:
                                    file_path.unlink()
                                
                                deleted_count += 1
                                deleted_size += group['file_size']
                                print(f"    已删除: {file_path}")
                            except Exception as e:
                                print(f"    删除失败 {file_path}: {e}")
                    else:
                        print("  已取消删除此组。")
                    
                    break
                else:
                    print(f"  请输入 1 到 {len(group['files'])} 之间的数字")
            except ValueError:
                print("  无效输入，请重新输入")
    
    print(f"\n{'=' * 80}")
    print(f"清理完成！共删除 {deleted_count} 个文件，释放 {format_file_size(deleted_size)} 空间")
    print("=" * 80)


def main():
    """
    主函数
    """
    parser = argparse.ArgumentParser(
        description='重复文件清理工具 - 通过MD5哈希值查找并清理重复文件',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog='''
使用示例:
  python clearfiles.py /path/to/directory        扫描指定目录
  python clearfiles.py /path/to/directory --only-report  仅报告不清理
  python clearfiles.py /path/to/directory --no-ignore-hard-links  包含硬链接
        '''
    )
    
    parser.add_argument('directory', nargs='?', help='要扫描的目标文件夹路径')
    parser.add_argument('--only-report', action='store_true', 
                        help='仅显示报告，不进入清理交互模式')
    parser.add_argument('--block-size', type=int, default=65536,
                        help='计算哈希时的块大小（字节），默认65536 (64KB)')
    parser.add_argument('--no-ignore-hard-links', action='store_true',
                        help='不忽略硬链接（默认忽略硬链接，即同一文件的多个链接视为同一个文件）')
    
    args = parser.parse_args()
    
    # 如果没有提供目录参数，提示用户输入
    if not args.directory:
        args.directory = input("请输入要扫描的目标文件夹路径: ").strip()
    
    # 验证目录
    directory = Path(args.directory)
    if not directory.exists():
        print(f"错误: 目录不存在: {directory}")
        sys.exit(1)
    
    if not directory.is_dir():
        print(f"错误: 路径不是目录: {directory}")
        sys.exit(1)
    
    # 确定是否忽略硬链接
    ignore_hard_links = not args.no_ignore_hard_links
    
    # 查找重复文件
    duplicates = find_duplicate_files(directory, ignore_hard_links=ignore_hard_links)
    
    # 生成报表
    duplicate_groups = generate_report(duplicates)
    
    # 显示报表
    display_report(duplicate_groups)
    
    # 如果不是仅报告模式，进入交互式清理
    if not args.only_report and duplicate_groups:
        interactive_cleanup(duplicate_groups)


if __name__ == '__main__':
    main()
