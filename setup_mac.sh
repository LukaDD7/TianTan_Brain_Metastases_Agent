#!/bin/bash
# TiantanBM Agent — Local Mac Setup Script

# 1. Create Virtual Environment
echo "Creating conda environment 'tiantan_mac'..."
conda create -y -n tiantan_mac python=3.11

# 2. Install Dependencies
echo "Installing dependencies from requirements_mac.txt..."
conda activate tiantan_mac
pip install -r requirements_mac.txt

# 3. Setup .env file
echo "Initializing .env file..."
if [ ! -f .env ]; then
    cat <<EOT > .env
# TiantanBM Agent — Local Configuration
DASHSCOPE_API_KEY=your_key_here
ONCOKB_API_KEY=your_key_here
PUBMED_EMAIL=your_email@example.com

# Local Path Overrides
MEDICAL_PYTHON_PATH=$(which python)
EOT
    echo ".env created. Please fill in your API keys."
else
    echo ".env already exists. Skipping initialization."
fi

echo "Done! To start, run: conda activate tiantan_mac"
