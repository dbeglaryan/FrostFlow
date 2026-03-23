from setuptools import setup, find_packages

with open("README.md", encoding="utf-8") as f:
    long_description = f.read()

with open("requirements.txt", encoding="utf-8") as f:
    requirements = [
        line.strip() for line in f if line.strip() and not line.startswith("#")
    ]

setup(
    name="frostflow",
    version="3.0.0",
    description="Frostflow — Universal Download Engine",
    long_description=long_description,
    long_description_content_type="text/markdown",
    author="CipherForces",
    author_email="contact@cipherforces.com",
    url="https://github.com/dbeglaryan/frostflow",
    packages=find_packages(),
    include_package_data=True,
    package_data={
        "": ["web/*.html", "web/*.js", "web/*.css", "web/*.svg"],
    },
    install_requires=requirements,
    entry_points={
        "console_scripts": [
            "frostflow=omni_dl:main",
        ],
        "gui_scripts": [
            "frostflow-gui=main:start_gui",
        ],
    },
    python_requires=">=3.10",
    license="MIT",
    classifiers=[
        "Development Status :: 4 - Beta",
        "Environment :: Desktop Environment",
        "Intended Audience :: End Users/Desktop",
        "License :: OSI Approved :: MIT License",
        "Operating System :: OS Independent",
        "Programming Language :: Python :: 3",
        "Programming Language :: Python :: 3.10",
        "Programming Language :: Python :: 3.11",
        "Programming Language :: Python :: 3.12",
        "Programming Language :: Python :: 3.13",
        "Topic :: Internet :: WWW/HTTP",
        "Topic :: Utilities",
    ],
    keywords=[
        "download", "manager", "video", "scraper", "parallel",
        "accelerator", "youtube", "yt-dlp", "cli",
    ],
)
